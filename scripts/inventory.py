"""Private TWSE inventory cost research, with resumable FinMind ingestion."""
import argparse
from collections import defaultdict
import csv
from datetime import date, datetime, timezone
from decimal import Decimal
import gzip
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

START = "2021-12-02"
API = "https://api.finmindtrade.com/api/v4/data"
DIRECTORY = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
FEEDS = ("TaiwanStockPrice", "TaiwanStockInstitutionalInvestorsBuySell",
         "TaiwanStockShareholding", "TaiwanStockDividend",
         "TaiwanStockCapitalReductionReferencePrice")
ZERO = Decimal(0)

class DownloadPaused(RuntimeError):
    """Retry the current batch in the next scheduled run."""


def db_at(path):
    db = sqlite3.connect(path)
    db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS request (
          dataset TEXT, ticker TEXT, start TEXT, end TEXT, received TEXT NOT NULL,
          row_count INTEGER NOT NULL, payload BLOB NOT NULL,
          PRIMARY KEY (dataset,ticker,start,end)
        );
        CREATE TABLE IF NOT EXISTS price (
          ticker TEXT, day TEXT, close TEXT NOT NULL, volume INTEGER NOT NULL,
          amount INTEGER NOT NULL, PRIMARY KEY(ticker,day)
        );
        CREATE TABLE IF NOT EXISTS flow (
          ticker TEXT, day TEXT, buy INTEGER NOT NULL, sell INTEGER NOT NULL,
          PRIMARY KEY(ticker,day)
        );
        CREATE TABLE IF NOT EXISTS holding (
          ticker TEXT, day TEXT, shares INTEGER NOT NULL, pct TEXT NOT NULL,
          PRIMARY KEY(ticker,day)
        );
        CREATE TABLE IF NOT EXISTS action (
          ticker TEXT, day TEXT, kind TEXT, ratio TEXT, cash TEXT,
          PRIMARY KEY(ticker,day,kind)
        );
    """)
    return db


def dataset_rows(db, dataset, ticker="", start="", end="", *, refresh=False, deadline=None):
    key = (dataset,ticker,start,end)
    existing = db.execute("SELECT payload FROM request WHERE dataset=? AND ticker=? AND start=? AND end=?", key).fetchone()
    if existing and not refresh:
        return json.loads(gzip.decompress(existing[0]))
    params = dict(dataset=dataset)
    if ticker:
        params["data_id"] = ticker
    if start:
        params.update(start_date=start, end_date=end)
    token = os.environ.get("FINMIND_TOKEN")
    headers = {"User-Agent": "ForeignCostRadar/History", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(API + "?" + urlencode(params), headers=headers)
    for attempt in range(3):
        if deadline is not None and time.monotonic()+60>deadline:
            raise DownloadPaused("本次下載時段已滿，保留回補進度")
        time.sleep(13)  # <= 277 requests per rolling hour on a single runner
        try:
            with urlopen(request, timeout=40) as response:
                body = json.load(response)
            if str(body.get("status")) in {"402","429"}:
                raise DownloadPaused("FinMind 額度用盡，已保留完成的下載進度")
            if body.get("status") != 200 or not isinstance(body.get("data"), list):
                raise RuntimeError(f"{dataset} 回應未通過驗證 (狀態 {body.get('status')})")
            rows = body["data"]
            with db:
                db.execute("INSERT OR REPLACE INTO request VALUES (?,?,?,?,?,?,?)",
                           (*key,datetime.now(timezone.utc).isoformat(),len(rows),gzip.compress(json.dumps(rows,ensure_ascii=False).encode())))
            return rows
        except HTTPError as error:
            if error.code in {402,429}:
                raise DownloadPaused("FinMind 限流，已保留完成的下載進度") from None
            if error.code < 500 or attempt == 2:
                raise RuntimeError(f"{dataset} HTTP {error.code}") from None
        except (URLError, TimeoutError):
            if attempt == 2:
                raise RuntimeError(f"{dataset} 連線失敗，已保留完成的下載進度") from None
        time.sleep(2 ** (attempt+1))
    raise AssertionError("unreachable")


def issuer_directory(*, otc=False):
    url = 'https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O' if otc else DIRECTORY
    code_key, date_key, name_key = ('SecuritiesCompanyCode', 'DateOfListing', 'CompanyAbbreviation') if otc else ('公司代號', '上市日期', '公司簡稱')
    with urlopen(url,timeout=35) as response:
        rows = json.load(response)
    result = {}
    for row in rows:
        code, listed = row[code_key].strip(), row[date_key].strip()
        if not re.fullmatch(r"[1-9]\d{3}", code) or not re.fullmatch(r"\d{8}", listed):
            continue
        result[code] = (row[name_key].strip(), datetime.strptime(listed, "%Y%m%d").date().isoformat())
    if len(result) < (700 if otc else 900):
        raise ValueError("上櫃公司目錄涵蓋不足" if otc else "上市公司目錄涵蓋不足")
    return result


def whole(value):
    number = int(value)
    if Decimal(str(value)) != number or number < 0:
        raise ValueError("invalid share or amount")
    return number


def nonnegative(value):
    number = Decimal(str(value))
    if not number.is_finite() or number < 0:
        raise ValueError("invalid price or ratio")
    return str(number)


def normalise(db, ticker, start, end, downloads):
    prices, flows, holdings, dividends, reductions = downloads
    tables = defaultdict(dict)
    def add(table, day, row):
        seen = tables[table]
        if day in seen and seen[day] != row:
            raise ValueError(f"Conflicting duplicate {ticker} {day} {table}")
        seen[day] = row
    def check(row):
        day = date.fromisoformat(row["date"]).isoformat()
        if row["stock_id"] != ticker or not start <= day <= end:
            raise ValueError(f"Wrong ticker or date: {ticker} {day}")
        return day
    for row in prices:
        add("price",check(row),(nonnegative(row["close"]),whole(row["Trading_Volume"]),whole(row["Trading_money"])))
    for row in flows:
        day = check(row)
        if row["name"] == "Foreign_Investor":
            add("flow",day,(whole(row["buy"]),whole(row["sell"])))
    for row in holdings:
        pct = nonnegative(row["ForeignInvestmentSharesRatio"])
        if Decimal(pct)>100:
            raise ValueError(f"Invalid holding ratio: {ticker}")
        add("holding",check(row),(whole(row["ForeignInvestmentShares"]),pct))
    actions = set()
    for row in dividends:
        check(row)
        for column, kind in (("StockExDividendTradingDate","stock_dividend_pending"),
                             ("CashExDividendTradingDate","cash_dividend")):
            day = row.get(column)
            if day and start <= date.fromisoformat(day).isoformat() <= end:
                actions.add((ticker,day,kind,None,None))
    for row in reductions:
        actions.add((ticker,check(row),"reduction_or_split_pending",None,None))
    with db:
        for table, rows in tables.items():
            width = len(next(iter(rows.values())))+2
            db.executemany(f"INSERT OR REPLACE INTO {table} VALUES ({','.join(['?']*width)})",
                           ((ticker,day,*values) for day,values in rows.items()))
        db.executemany("INSERT OR IGNORE INTO action VALUES (?,?,?,?,?)",actions)


def estimate(rows, actions):
    """Aggregate rolling cost, tracking the shares priced by assumptions."""
    shares = cost = uncertain = ZERO
    initialized = False
    outputs = []
    for day, close_text, volume, amount, buy, sell, actual, pct in rows:
        close = Decimal(close_text) if close_text is not None else None
        events = actions.get(day, ())
        flags = []
        complete = (close is not None and close > 0 and volume is not None and volume > 0
                    and amount > 0 and buy is not None and sell is not None and actual is not None
                    and max(buy,sell) <= volume)
        if not complete:
            initialized = False
            flags.append("缺少或無法配對當日行情、買賣或持股")
        else:
            average = Decimal(amount)/volume
            structural = [(kind, ratio, cash) for kind,ratio,cash in events if kind!="cash_dividend"]
            resolved = all(ratio is not None for _,ratio,_ in structural)
            if not initialized or not resolved:
                shares = Decimal(actual)
                cost = shares * close
                uncertain = shares
                initialized = True
                flags.append("以當日收盤價估計期初持股成本" if resolved else "公司行動比例待核對，以收盤價重新估計")
            else:
                for _,ratio,cash in structural:
                    old_shares = shares
                    shares *= Decimal(ratio)
                    uncertain *= Decimal(ratio)
                    if cash is not None:
                        cost = max(ZERO,cost-old_shares*Decimal(cash))
                shares += buy
                cost += Decimal(buy)*average
                if sell > shares:
                    flags.append("賣出股數超過可推估庫存")
                remaining = max(ZERO,shares-sell)
                factor = remaining/shares if shares else ZERO
                cost *= factor
                uncertain *= factor
                correction = Decimal(actual)-remaining
                if correction>0:
                    cost += correction*average
                    uncertain += correction
                elif correction<0:
                    scale = Decimal(actual)/remaining
                    cost *= scale
                    uncertain *= scale
                if correction:
                    flags.append("官方持股校正 Δ"+format(correction,'f'))
                shares = Decimal(actual)
        avg = cost/shares if complete and shares else None
        market = Decimal(actual)*close if actual is not None and close is not None else None
        outputs.append(dict(date=day,close=close,shares=actual,holdingPct=pct,
                            estimatedCost=avg,totalCost=cost if complete else None,
                            marketValue=market,unrealizedPct=((market/cost)-1)*100 if complete and market is not None and cost>0 else None,
                            assumedSharePct=(uncertain/shares)*100 if complete and shares else None,flags=flags,complete=complete))
    return outputs


def import_verified_actions(db, path):
    """Load verified share-count multipliers and cash returned per old share."""
    with path.open(encoding="utf-8-sig",newline="") as file:
        rows = []
        seen = set()
        for row in csv.DictReader(file):
            ticker = row["ticker"]
            day = date.fromisoformat(row["date"]).isoformat()
            kind = row["kind"]
            if not re.fullmatch(r"[1-9]\d{3}",ticker) or kind not in {
                "split", "stock_dividend", "capital_reduction"
            }:
                raise ValueError(f"Invalid corporate action: {ticker} {day}")
            if (ticker,day) in seen:
                raise ValueError(f"Use one combined corporate action per ticker and date: {ticker} {day}")
            seen.add((ticker,day))
            ratio = nonnegative(row["ratio"])
            cash = nonnegative(row["cash"]) if row.get("cash") else None
            if Decimal(ratio)<=0 or (cash is not None and kind!="capital_reduction"):
                raise ValueError(f"Invalid ratio or cash return: {ticker} {day}")
            rows.append((ticker,day,kind,ratio,cash))
    with db:
        db.executemany("INSERT OR REPLACE INTO action VALUES (?,?,?,?,?)",rows)


def export(db, tickers, start, end, output):
    calendar = [r["date"] for r in dataset_rows(db,"TaiwanStockTradingDate") if start<=r["date"]<=end]
    calendar = sorted(set(calendar))
    if not calendar:
        raise ValueError("指定區間沒有已驗證的交易日")
    histories, summaries = {}, []
    for ticker,(name,listed) in sorted(tickers.items()):
        data = {}
        for table, columns in (("price","day,close,volume,amount"),("flow","day,buy,sell"),("holding","day,shares,pct")):
            data[table] = {day:values for day,*values in db.execute(
                f"SELECT {columns} FROM {table} WHERE ticker=? AND day>=? AND day<=?",(ticker,start,end))}
        events = defaultdict(list)
        for day,*event in db.execute("SELECT day,kind,ratio,cash FROM action WHERE ticker=? ORDER BY day,kind",(ticker,)):
            events[day].append(event)
        for day, day_events in events.items():
            if any(ratio is not None for _,ratio,_ in day_events):
                events[day] = [event for event in day_events if not event[0].endswith("_pending")]
        history = estimate([(d,*data["price"].get(d,(None,None,None)),*data["flow"].get(d,(None,None)),
                             *data["holding"].get(d,(None,None))) for d in calendar if d>=listed],events)
        if not history:
            continue
        histories[ticker] = history
        last = history[-1]
        coverage = sum(r["complete"] for r in history)
        summaries.append(dict(code=ticker,name=name,expected=len(history),complete=coverage,
                              counts={k:len(v) for k,v in data.items()},
                              events=sum(map(len,events.values())),last=last))
    def json_number(value):
        if isinstance(value,Decimal):
            return float(value)
        raise TypeError(type(value).__name__)
    doc = dict(source="FinMind（原始來源：臺灣證券交易所）",first=calendar[0],asof=calendar[-1],
               tradingDays=len(calendar),stocks=summaries,history=histories)
    tmp = output.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc,ensure_ascii=False,default=json_number,separators=(",",":")),encoding="utf-8")
    tmp.replace(output)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--start",default=START)
    parser.add_argument("--end",required=True)
    parser.add_argument("--fetch-start",help="以較短區間補抓，成本仍從 --start 起算")
    parser.add_argument("--tickers",nargs="+")
    parser.add_argument("--refresh",action="store_true",help="重新抓取既有指定區間")
    parser.add_argument("--verified-actions",type=Path)
    args=parser.parse_args()
    date.fromisoformat(args.start)
    date.fromisoformat(args.end)
    if args.start>args.end:
        parser.error("開始日期晚於結束日期")
    fetch_start = args.fetch_start or args.start
    date.fromisoformat(fetch_start)
    if not args.start<=fetch_start<=args.end:
        parser.error("補抓起日需位於計算區間內")
    directory=issuer_directory()
    if args.tickers:
        missing=set(args.tickers)-directory.keys()
        if missing:
            parser.error("上市公司清單缺少代號 "+",".join(sorted(missing)))
        directory={ticker:directory[ticker] for ticker in args.tickers}
    with db_at(args.database) as db:
        if args.verified_actions:
            import_verified_actions(db,args.verified_actions)
        dataset_rows(db,"TaiwanStockTradingDate",refresh=args.refresh)
        for ticker,(_,listed) in sorted(directory.items()):
            start=max(fetch_start,listed)
            if start>args.end:
                continue
            downloads=[dataset_rows(db,feed,ticker,start,args.end,refresh=args.refresh) for feed in FEEDS]
            normalise(db,ticker,start,args.end,downloads)
            print("已驗證",ticker,*(len(group) for group in downloads),flush=True)
        export(db,directory,args.start,args.end,args.output)


if __name__=="__main__":
    main()
