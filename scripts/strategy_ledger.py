"""Carry forward the private strategy ledger using the radar's price data."""

import argparse
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
from functools import cache
import json
import os
from pathlib import Path
import re
import time

from listed_daily import SITE, SYNC, PrivateStore, connect, stock_dates
from ledger_performance import update_performance
from five_year_buy_average import verified_events


LEDGER = SYNC + "?dataset=strategy-ledger"
LOT = 1000
EXCLUDED_CODES = {"6141"}
WINDOW = 60
LONG_WINDOW = 120
MARKET_GAP_RULE = "signal-close-gap-v1"
HALTS = verified_events()
ACCOUNTS = {
    WINDOW: {"A": 0.30, "B": 0.40, "C": 0.50},
    LONG_WINDOW: {"E": 0.30, "F": 0.40, "G": 0.50},
}


def price(value):
    return isinstance(value, (float, int)) and 0 < value < float("inf")


def dollars(value):
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def validate(ledger):
    accounts = ledger["accounts"]
    actual = {item["account"]: item["threshold"] for item in accounts}
    legacy = ACCOUNTS[WINDOW]
    extended = {**legacy, **ACCOUNTS[LONG_WINDOW]}
    if len(actual) != len(accounts) or actual not in (legacy, extended):
        raise ValueError("The strategy accounts or their thresholds are invalid")
    if actual == extended and ledger["valuation120"]["date"] != ledger["valuation"]["date"]:
        raise ValueError("The two strategy groups have inconsistent trading dates")
    if ledger["accountD"]["ticker"] != "0050" or not price(ledger["accountD"]["entryPriceTwd"]):
        raise ValueError("Expected the existing 0050 benchmark")
    for account in accounts:
        if account["account"] in ACCOUNTS[LONG_WINDOW] and account.get("costPeriod") != LONG_WINDOW:
            raise ValueError("Expected a 120-session cost period for E, F and G")
        codes = [item["code"] for item in account["holdings"]]
        if account["cashTwd"] < 0 or len(set(codes)) != len(codes):
            raise ValueError("Ledger balance or position list is invalid")
        if any(item["shares"] <= 0 or not price(item["costIncludingFeeTwd"]) for item in account["holdings"]):
            raise ValueError("Ledger contains an invalid position")
    return ledger


def official(path, version=None):
    suffix = f"?ledger={version}" if version else ""
    with connect(f"{SITE}/data/{path}{suffix}") as response:
        return json.load(response)


def estimated_cost(rows, window, period=WINDOW):
    if len(window) != period:
        return None
    values = [rows.get(day) for day in window]
    if any(not r or not price(r.get("volume")) or not price(r.get("amount")) or
           not isinstance(r.get("foreignBuy"), (int, float)) or r["foreignBuy"] < 0 for r in values):
        return None
    buy = sum(r["foreignBuy"] for r in values)
    return sum(r["amount"] / r["volume"] * r["foreignBuy"] for r in values) / buy if buy else None


class Market:
    def __init__(self, listed, manifest, ranks):
        self.listed = listed
        self.manifest = manifest
        self.ranks = {period: {row["date"]: row for row in rows} for period, rows in ranks.items()}
        if manifest["days"][-1] != manifest["asof"] or any(
            max(rows, default=None) != manifest["asof"] for rows in self.ranks.values()
        ):
            raise ValueError("The official calendar and strategy rankings are still synchronizing")

    @cache
    def history(self, code):
        if code in self.listed:
            stock = self.listed[code]
        elif code in self.manifest["catalog"]:
            stock = official(f"stocks/{code}.json", self.manifest["generated"])
        else:
            return {}
        return {row["date"]: row for row in stock["rows"]}

    def ranking(self, day, window, period=WINDOW):
        candidates = []
        eligible = 0
        for code, stock in self.listed.items():
            if code in EXCLUDED_CODES:
                continue
            if not re.fullmatch(r"[1-9]\d{3}", code):
                continue
            rows = self.history(code)
            close = rows.get(day, {}).get("close")
            cost = estimated_cost(rows, window, period)
            if not price(close) or not price(cost):
                continue
            eligible += 1
            if cost > close:
                candidates.append(dict(code=code, name=stock["name"], market="上市", closeTwd=close,
                                       estimatedCostTwd=cost, gapPct=100 * (cost / close - 1)))
        otc = self.ranks[period].get(day)
        if eligible < 800 or not otc or not otc["top"]:
            raise ValueError(f"{day} 的 {period} 日市場排行涵蓋不足，保留原帳本")
        candidates.extend(dict(code=row["code"], name=row["name"], market="上櫃", closeTwd=row["close"],
                               estimatedCostTwd=row["c"], gapPct=row["higher"]) for row in otc["top"])
        combined = sorted(candidates, key=lambda x: (-x["gapPct"], x["code"]))[:10]
        for rank, item in enumerate(combined, 1):
            item["rank"] = rank
        return dict(signalDate=day, status="awaiting_opening_quotes", candidates=combined,
                    listedEligible=eligible, otcEligible=otc.get("eligible"))


def trade(account, day, code, side, shares, quote, assumptions):
    gross = dollars(Decimal(str(quote)) * shares)
    fee = max(assumptions["minimumTwd"], dollars(Decimal(gross) * Decimal(str(assumptions["rate"]))))
    tax = dollars(Decimal(gross) * Decimal("0.003")) if side == "sell" else 0
    item = dict(date=day, side=side, code=code, shares=shares, priceTwd=quote,
                grossTwd=gross, feeTwd=fee, taxTwd=tax)
    holding = next((p for p in account["holdings"] if p["code"] == code), None)
    if side == "buy":
        total = gross + fee
        if account["cashTwd"] < total:
            return False
        account["cashTwd"] -= total
        if holding is None:
            holding = dict(code=code, shares=0, costIncludingFeeTwd=0)
            account["holdings"].append(holding)
        holding["shares"] += shares
        holding["costIncludingFeeTwd"] += total
    else:
        item["realizedTwd"] = gross - fee - tax - holding["costIncludingFeeTwd"]
        account["cashTwd"] += gross - fee - tax
        account["holdings"].remove(holding)
    account["trades"].append(item)
    account["feesAndTaxTwd"] = account.get("feesAndTaxTwd", 0) + fee + tax
    return True


def trailing_days(days, day, period):
    end = days.index(day) + 1
    return days[max(0, end - period):end]


def halted(code, day):
    return any(start <= day <= end for start, end in
               (event["halt"] for event in HALTS.get(code, ()) if "halt" in event))


def halt_mark(market, code, day):
    closes = ((d, row["close"]) for d, row in market.history(code).items()
              if d < day and price(row.get("close")))
    return max(closes, default=(None, None))[1]


def repair_halt_marks(ledger, market):
    changed = False
    for period, group in ACCOUNTS.items():
        suffix = "" if period == WINDOW else str(period)
        current = ledger.get("valuation" + suffix)
        if not current:
            continue
        valuations = {**ledger.get("valuationHistory" + suffix, {}), current["date"]: current}
        accounts = [a for a in ledger["accounts"] if a["account"] in group]
        for day, status in ledger.get("sessionStatus" + suffix, {}).items():
            fields = ("missingOpeningQuotes", "missingHoldingCosts")
            suspended = {code for field in fields for code in status.get(field, ()) if halted(code, day)}
            if not suspended:
                continue
            for field in fields:
                status[field] = sorted(set(status.get(field, ())) - suspended)
            status["suspended"] = sorted(set(status.get("suspended", ())) | suspended)
            changed = True
            for code in suspended:
                held = any(sum(t["shares"] if t["side"] == "buy" else -t["shares"]
                               for t in account["trades"] if t["date"] <= day and t["code"] == code) > 0
                           for account in accounts)
                close = halt_mark(market, code, day) if held and day in valuations else None
                if price(close):
                    valuations[day]["closeTwdByCode"].setdefault(code, close)
    return changed


def advance_day(ledger, market, day, previous, days, period=WINDOW):
    suffix = "" if period == WINDOW else str(period)
    prior_window = trailing_days(days, previous, period)
    window = trailing_days(days, day, period)
    plan = ledger["nextOpeningPlan" + suffix]
    if plan["signalDate"] != previous or plan.get("executionDate", day) != day:
        raise ValueError(f"{day} 前一交易日的買進計畫缺漏")
    next_plan = market.ranking(day, window, period)
    assumptions = ledger["buyFeeAssumptions"]
    missing_opens = set()
    missing_cost = set()
    suspended = set()
    marked = {}
    for account in ledger["accounts"]:
        if account["account"] not in ACCOUNTS[period]:
            continue
        threshold = account["threshold"]
        sold = set()
        for holding in account["holdings"][:]:
            code = holding["code"]
            if halted(code, day):
                suspended.add(code)
                continue
            quotes = market.history(code)
            cost = estimated_cost(quotes, prior_window, period)
            signal_close = quotes.get(previous, {}).get("close")
            if not price(cost) or not price(signal_close):
                missing_cost.add(code)
                continue
            if cost < signal_close * (1 + threshold):
                quote = quotes.get(day, {}).get("open")
                if price(quote):
                    trade(account, day, code, "sell", holding["shares"], quote, assumptions)
                    sold.add(code)
                else:
                    missing_opens.add(code)
        picks = [x["code"] for x in plan["candidates"] if x["gapPct"] >= threshold * 100 and x["code"] not in sold and x["code"] not in EXCLUDED_CODES]
        paused_picks = {code for code in picks if halted(code, day)}
        suspended.update(paused_picks)
        held = {p["code"] for p in account["holdings"]}
        opens = {code: None if code in paused_picks else market.history(code).get(day, {}).get("open") for code in picks}
        missing_opens.update(code for code in picks if code not in paused_picks and not price(opens[code]))
        for code in picks:
            if code not in held and price(opens[code]) and trade(account, day, code, "buy", LOT, opens[code], assumptions):
                held.add(code)
        if set(picks) <= held:
            while True:
                bought = False
                for code in picks:
                    if price(opens[code]) and trade(account, day, code, "buy", LOT, opens[code], assumptions):
                        bought = True
                if not bought:
                    break
        for holding in account["holdings"]:
            code = holding["code"]
            close = halt_mark(market, code, day) if code in suspended else market.history(code).get(day, {}).get("close")
            if price(close):
                marked[code] = close
    valuation = ledger["valuation" + suffix]
    ledger.setdefault("valuationHistory" + suffix, {})[valuation["date"]] = deepcopy(valuation)
    ledger["valuation" + suffix] = dict(date=day, closeTwdByCode=marked)
    ledger.setdefault("signalHistory" + suffix, {})[previous] = plan
    ledger["nextOpeningPlan" + suffix] = next_plan
    if period == WINDOW:
        close = market.history("0050").get(day, {}).get("close")
        if price(close):
            ledger["accountD"].update(closeTwd=close, valuationDate=day)
    ledger.setdefault("sessionStatus" + suffix, {})[day] = {
        "missingOpeningQuotes": sorted(missing_opens), "missingHoldingCosts": sorted(missing_cost),
        "suspended": sorted(suspended)
    }


def add_long_accounts(ledger, market, days, available):
    if any(account["account"] in ACCOUNTS[LONG_WINDOW] for account in ledger["accounts"]):
        return False
    signal = ledger["firstSignalDate"]
    executed = ledger["earliestExecutionDate"]
    through = ledger["valuation"]["date"]
    start = days.index(signal)
    end = days.index(through)
    sessions = days[start + 1:end + 1]
    if not sessions or sessions[0] != executed or not set([signal, *sessions]) <= available:
        raise ValueError("上市行情缺少起始區間，暫停建立 120 日帳號")
    capital = ledger["initialCapitalPerAccountTwd"]
    for account, threshold in ACCOUNTS[LONG_WINDOW].items():
        ledger["accounts"].append(dict(account=account, threshold=threshold, cashTwd=capital, holdings=[],
                                       trades=[], feesAndTaxTwd=0, costPeriod=LONG_WINDOW,
                                       firstSignalDate=signal, earliestExecutionDate=executed))
    ledger["valuation120"] = dict(date=signal, closeTwdByCode={})
    window = trailing_days(days, signal, LONG_WINDOW)
    ledger["nextOpeningPlan120"] = market.ranking(signal, window, LONG_WINDOW)
    for day in sessions:
        advance_day(ledger, market, day, ledger["valuation120"]["date"], days, LONG_WINDOW)
    return True


def replay_market_gap(ledger, market, days, available):
    """Rebuild strategy accounts from their original signal and execution dates."""
    through = ledger["valuation"]["date"]
    capital = ledger["initialCapitalPerAccountTwd"]
    benchmark = deepcopy(ledger["accountD"])
    for period, group in ACCOUNTS.items():
        suffix = "" if period == WINDOW else str(period)
        accounts = [account for account in ledger["accounts"] if account["account"] in group]
        starts = {(account.get("firstSignalDate", ledger["firstSignalDate"]),
                   account.get("earliestExecutionDate", ledger["earliestExecutionDate"]))
                  for account in accounts}
        if len(starts) != 1 or {account["account"] for account in accounts} != group.keys():
            raise ValueError("策略帳號缺少可共同重算的起始日")
        (signal, execution), = starts
        start = days.index(signal)
        sessions = days[start + 1:days.index(through) + 1]
        window = trailing_days(days, signal, period)
        if len(window) != period or not sessions or sessions[0] != execution or not set(window + sessions) <= available:
            raise ValueError(f"{period} 日策略缺少完整起始交易日，保留原帳本")
        for account in accounts:
            account.update(cashTwd=capital, holdings=[], trades=[], feesAndTaxTwd=0)
        for name in ("valuationHistory", "signalHistory", "sessionStatus"):
            ledger[name + suffix] = {}
        ledger["valuation" + suffix] = dict(date=signal, closeTwdByCode={})
        ledger["nextOpeningPlan" + suffix] = market.ranking(signal, window, period)
        for day in sessions:
            previous = ledger["valuation" + suffix]["date"]
            advance_day(ledger, market, day, previous, days, period)
    ledger["accountD"] = benchmark
    for day, values in ledger.get("performance", {}).get("closes", {}).items():
        ledger["performance"]["closes"][day] = {code: value for code, value in values.items() if code in ("D", "TAIEX")}
    ledger["tradingRule"] = MARKET_GAP_RULE


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=Path)
    args = parser.parse_args()
    store = PrivateStore(os.environ.get("PRIVATE_LISTED_SYNC_CODE", "").strip())
    data, revision = store.read(LEDGER, missing=True)
    if args.seed:
        if data is not None:
            print("Private ledger already exists; existing records retained.")
            return
        data = validate(json.loads(args.seed.read_text(encoding="utf-8-sig")))
        store.write(LEDGER, data, create=True)
        print("Existing encrypted ledger seeded.")
        return
    if data is None:
        print("Private ledger is waiting for the existing records to be imported.")
        return
    validate(data)
    listed, _ = store.read(SYNC)
    manifest = official("manifest.json")
    market = Market(listed, manifest, {
        period: official(f"ranks/{period}-stocks.json", manifest["generated"]) for period in ACCOUNTS
    })
    if official("manifest.json")["generated"] != manifest["generated"]:
        raise ValueError("Official market data changed during the ledger update")
    previous = data["valuation"]["date"]
    available = set(stock_dates(listed))
    days = manifest["days"]
    if previous not in days:
        raise ValueError("The last ledger date is missing from the official calendar")
    migrated = add_long_accounts(data, market, days, available)
    replayed = data.get("tradingRule") != MARKET_GAP_RULE
    if replayed:
        replay_market_gap(data, market, days, available)
    pending = days[days.index(previous) + 1:]
    for day in pending:
        if day not in available:
            print(f"Waiting for private listed prices for {day}.")
            break
        for period, suffix in ((WINDOW, ""), (LONG_WINDOW, "120")):
            advance_day(data, market, day, data["valuation" + suffix]["date"], days, period)
    repaired = repair_halt_marks(data, market)
    performance_updated = update_performance(data, market, days, preserve_benchmarks=replayed)
    if not migrated and not replayed and not repaired and not performance_updated and data["valuation"]["date"] == previous:
        print(f"No new common trading session after {previous}.")
        return
    if official("manifest.json")["generated"] != manifest["generated"]:
        raise ValueError("Official market data changed while generating trades")
    saved = store.write(LEDGER, validate(data), revision)
    for _ in range(9):
        current, current_revision = store.read(LEDGER)
        if current_revision == saved and current == data:
            if replayed:
                print("Replayed six strategy accounts using estimated foreign cost versus signal-day close.")
            if migrated:
                print("Added E, F and G using the original strategy start date and 120-session prices.")
            if performance_updated:
                print(f'Verified performance observations for {len(data["performance"]["closes"])} close-of-session date(s).')
            print(f'Private strategy ledger verified through {data["valuation"]["date"]}.')
            return
        time.sleep(10)
    raise RuntimeError("New private ledger revision could not be verified")


if __name__ == "__main__":
    main()
