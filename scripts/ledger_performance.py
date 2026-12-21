"""Build verified close-of-session strategy values and common-start benchmarks."""

from datetime import date
import json
from urllib.error import URLError

from listed_daily import connect


TAIEX = "https://openapi.twse.com.tw/v1/indicesReport/MI_5MINS_HIST"


def positive(value):
    return isinstance(value, (int, float)) and 0 < value < float("inf")


def index_quotes():
    with connect(TAIEX) as response:
        rows = json.load(response)
    quotes = {}
    for row in rows:
        roc = row["Date"]
        day = date(int(roc[:3]) + 1911, int(roc[3:5]), int(roc[5:])).isoformat()
        opening, close = (float(row[key].replace(",", "")) for key in ("OpeningIndex", "ClosingIndex"))
        if positive(opening) and positive(close):
            quotes[day] = {"open": opening, "close": close}
    return quotes


def account_closes(account, capital, valuations, dates):
    trades = iter(sorted(account["trades"], key=lambda item: item["date"]))
    trade = next(trades, None)
    cash, positions, points = capital, {}, {}
    for day in dates:
        while trade and trade["date"] <= day:
            code = trade["code"]
            units = positions.get(code, 0)
            fee = trade["feeTwd"] + trade["taxTwd"]
            if trade["side"] == "buy":
                cash -= trade["grossTwd"] + fee
                positions[code] = units + trade["shares"]
            elif trade["side"] == "sell" and units >= trade["shares"]:
                cash += trade["grossTwd"] - fee
                remaining = units - trade["shares"]
                if remaining:
                    positions[code] = remaining
                else:
                    del positions[code]
            else:
                raise ValueError("Cannot reconcile account trade history")
            trade = next(trades, None)
        if day in valuations:
            closes = valuations[day]["closeTwdByCode"]
            if all(positive(closes.get(code)) for code in positions):
                points[day] = cash + sum(units * closes[code] for code, units in positions.items())
    expected = {item["code"]: item["shares"] for item in account["holdings"]}
    if trade or abs(cash - account["cashTwd"]) > 0.01 or positions != expected:
        raise ValueError("Cannot reconcile historical account values with the saved balance")
    return points


def update_performance(ledger, market, calendar, *, preserve_benchmarks=False):
    start = ledger["earliestExecutionDate"]
    through = ledger["valuation"]["date"]
    dates = [day for day in calendar if start <= day <= through]
    if not dates:
        return False
    capital = ledger["initialCapitalPerAccountTwd"]
    current = ledger.get("performance", {})
    previous = current.get("closes", {})
    # Existing months survive rollover of the official index feed.
    closes = {day: {**previous.get(day, {})} for day in dates}
    for account in ledger["accounts"]:
        suffix = "120" if account.get("costPeriod") == 120 else ""
        latest = ledger["valuation" + suffix]
        valuations = {**ledger.get("valuationHistory" + suffix, {}), latest["date"]: latest}
        for day, value in account_closes(account, capital, valuations, dates).items():
            closes[day][account["account"]] = value
    baselines = {**current.get("baselines", {})}
    etf = market.history("0050")
    initial = ledger["benchmarkOpeningValues"] if ledger.get("benchmarkBaseDate") == start else {}
    open_0050 = ((baselines.get("D") if preserve_benchmarks else None) or
                 etf.get(start, {}).get("open") or initial.get("0050"))
    if positive(open_0050):
        baselines["D"] = open_0050
    if any("TAIEX" not in closes[day] for day in dates):
        try:
            index = index_quotes()
        except (URLError, TimeoutError, ValueError, KeyError, TypeError):
            print("Official TAIEX prices unavailable; keeping verified benchmark observations.")
            index = {}
        open_index = ((baselines.get("TAIEX") if preserve_benchmarks else None) or
                      index.get(start, {}).get("open") or initial.get("TAIEX"))
        if positive(open_index):
            baselines["TAIEX"] = open_index
        if positive(baselines.get("TAIEX")):
            for day in dates:
                close = index.get(day, {}).get("close")
                if positive(close) and (not preserve_benchmarks or "TAIEX" not in closes[day]):
                    closes[day]["TAIEX"] = capital * close / baselines["TAIEX"]
    if positive(baselines.get("D")):
        for day in dates:
            close = etf.get(day, {}).get("close")
            if positive(close) and (not preserve_benchmarks or "D" not in closes[day]):
                closes[day]["D"] = capital * close / baselines["D"]
    updated = dict(start=start, capital=capital, baselines=baselines, closes=closes)
    if updated == current:
        return False
    ledger["performance"] = updated
    return True
