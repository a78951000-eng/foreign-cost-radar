"""Carry forward the private 60-session strategy ledger using the radar's price data."""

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


LEDGER = SYNC + "?dataset=strategy-ledger"
LOT = 1000
WINDOW = 60
ACCOUNTS = {"A": 0.30, "B": 0.40, "C": 0.50}


def price(value):
    return isinstance(value, (float, int)) and 0 < value < float("inf")


def dollars(value):
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def validate(ledger):
    accounts = ledger["accounts"]
    if {item["account"]: item["threshold"] for item in accounts} != ACCOUNTS or len(accounts) != 3:
        raise ValueError("Expected the existing A, B and C accounts with their original thresholds")
    if ledger["accountD"]["ticker"] != "0050" or not price(ledger["accountD"]["entryPriceTwd"]):
        raise ValueError("Expected the existing 0050 benchmark")
    for account in accounts:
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


def estimated_cost(rows, window):
    if len(window) != WINDOW:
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
        self.ranks = {row["date"]: row for row in ranks}
        if manifest["days"][-1] != manifest["asof"] or max(self.ranks) != manifest["asof"]:
            raise ValueError("The official calendar and 60-session rankings are still synchronizing")

    @cache
    def history(self, code):
        if code in self.listed:
            stock = self.listed[code]
        elif code in self.manifest["catalog"]:
            stock = official(f"stocks/{code}.json", self.manifest["generated"])
        else:
            return {}
        return {row["date"]: row for row in stock["rows"]}

    def ranking(self, day, window):
        candidates = []
        eligible = 0
        for code, stock in self.listed.items():
            if not re.fullmatch(r"[1-9]\d{3}", code):
                continue
            rows = self.history(code)
            close = rows.get(day, {}).get("close")
            cost = estimated_cost(rows, window)
            if not price(close) or not price(cost):
                continue
            eligible += 1
            if cost > close:
                candidates.append(dict(code=code, name=stock["name"], market="上市", closeTwd=close,
                                       estimatedCostTwd=cost, gapPct=100 * (cost / close - 1)))
        otc = self.ranks.get(day)
        if eligible < 800 or not otc or not otc["top"]:
            raise ValueError(f"{day} 市場排行涵蓋不足，保留原帳本")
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


def advance_day(ledger, market, day, previous, days):
    prior_window = days[days.index(previous) + 1 - WINDOW:days.index(previous) + 1]
    window = days[days.index(day) + 1 - WINDOW:days.index(day) + 1]
    plan = ledger["nextOpeningPlan"]
    if plan["signalDate"] != previous or plan.get("executionDate", day) != day:
        raise ValueError(f"{day} 前一交易日的買進計畫缺漏")
    next_plan = market.ranking(day, window)
    assumptions = ledger["buyFeeAssumptions"]
    missing_opens = set()
    missing_cost = set()
    marked = {}
    for account in ledger["accounts"]:
        threshold = account["threshold"]
        sold = set()
        for holding in account["holdings"][:]:
            code = holding["code"]
            cost = estimated_cost(market.history(code), prior_window)
            if cost is None:
                missing_cost.add(code)
                continue
            average_cost = holding["costIncludingFeeTwd"] / holding["shares"]
            if cost / average_cost - 1 < threshold:
                quote = market.history(code).get(day, {}).get("open")
                if price(quote):
                    trade(account, day, code, "sell", holding["shares"], quote, assumptions)
                    sold.add(code)
                else:
                    missing_opens.add(code)
        picks = [x["code"] for x in plan["candidates"] if x["gapPct"] >= threshold * 100 and x["code"] not in sold]
        held = {p["code"] for p in account["holdings"]}
        opens = {code: market.history(code).get(day, {}).get("open") for code in picks}
        missing_opens.update(code for code in picks if not price(opens[code]))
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
            close = market.history(code).get(day, {}).get("close")
            if price(close):
                marked[code] = close
    valuation = ledger.setdefault("valuation", {})
    ledger.setdefault("valuationHistory", {})[valuation["date"]] = deepcopy(valuation)
    ledger["valuation"] = dict(date=day, closeTwdByCode=marked)
    ledger.setdefault("signalHistory", {})[previous] = plan
    ledger["nextOpeningPlan"] = next_plan
    close = market.history("0050").get(day, {}).get("close")
    if price(close):
        ledger["accountD"].update(closeTwd=close, valuationDate=day)
    ledger.setdefault("sessionStatus", {})[day] = {
        "missingOpeningQuotes": sorted(missing_opens), "missingHoldingCosts": sorted(missing_cost)
    }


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
    market = Market(listed, manifest, official("ranks/60-stocks.json", manifest["generated"]))
    if official("manifest.json")["generated"] != manifest["generated"]:
        raise ValueError("Official market data changed during the ledger update")
    previous = data["valuation"]["date"]
    available = set(stock_dates(listed))
    days = manifest["days"]
    if previous not in days:
        raise ValueError("The last ledger date is missing from the official calendar")
    pending = days[days.index(previous) + 1:]
    for day in pending:
        if day not in available:
            print(f"Waiting for private listed prices for {day}.")
            break
        advance_day(data, market, day, data["valuation"]["date"], days)
    if data["valuation"]["date"] == previous:
        print(f"No new common trading session after {previous}.")
        return
    if official("manifest.json")["generated"] != manifest["generated"]:
        raise ValueError("Official market data changed while generating trades")
    saved = store.write(LEDGER, data, revision)
    for _ in range(9):
        current, current_revision = store.read(LEDGER)
        if current_revision == saved and current == data:
            print(f'Private strategy ledger verified through {data["valuation"]["date"]}.')
            return
        time.sleep(10)
    raise RuntimeError("New private ledger revision could not be verified")


if __name__ == "__main__":
    main()
