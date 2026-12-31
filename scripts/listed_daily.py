"""Update the private listed-market snapshot with dated TWSE and FinMind records."""

import argparse
import base64
from datetime import date, datetime
import gzip
import json
import math
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from inventory import API, whole
from update import quotes


SITE = "https://foreign-cost-radar.pages.dev"
SYNC = SITE + "/api/private-listed-sync"
STAGE = SYNC + "?dataset=listed-daily-stage"
PRICES = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
ETFS = {"0050", "00631L"}
SAMPLES = ETFS | {"2330"}
FLOW = "TaiwanStockInstitutionalInvestorsBuySell"
HOLDING = "TaiwanStockShareholding"
MAX_BYTES = 16 * 1024 * 1024
RETAIN_DAYS = 150
MIN_COVERAGE = 0.95


class Paused(RuntimeError):
    """Temporary pause that the next scheduled run can resume."""


def listed(code):
    return code in ETFS or bool(re.fullmatch(r"[1-9]\d{3}", code))


def encode(value, key):
    nonce = os.urandom(12)
    content = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return b"\x01" + nonce + AESGCM(key).encrypt(nonce, gzip.compress(content.encode()), None)


def decode(payload, key):
    if len(payload) < 30 or payload[:1] != b"\x01":
        raise ValueError("Unknown private snapshot format")
    return json.loads(gzip.decompress(AESGCM(key).decrypt(payload[1:13], payload[13:], None)))


def connect(url, *, method="GET", bearer=None, data=None, revision=None, create=False):
    headers = {"User-Agent": "ForeignCostRadar/PrivateListedDaily"}
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    if data is not None:
        headers["Content-Type"] = "application/octet-stream"
    if revision:
        headers["If-Match"] = f'"{revision}"'
    if create:
        headers["If-None-Match"] = "*"
    return urlopen(Request(url, headers=headers, data=data, method=method), timeout=25)


class PrivateStore:
    def __init__(self, code):
        match = re.fullmatch(r"FCR1\.([\w-]{43})\.([\w-]{43})\.([\w-]{43})", code, re.ASCII)
        if not match:
            raise ValueError("Set PRIVATE_LISTED_SYNC_CODE to the writable desktop pairing code")
        key, self.reader, self.writer = match.groups()
        self.key = base64.urlsafe_b64decode(key + "=")

    def read(self, url, *, missing=False):
        try:
            with connect(url, bearer=self.reader) as response:
                revision = response.headers.get("X-Sync-Revision")
                if not revision:
                    raise ValueError("Private snapshot is missing its revision")
                return decode(response.read(MAX_BYTES + 1), self.key), revision
        except HTTPError as error:
            if error.code == 404 and (missing or url == STAGE):
                return None, None
            raise

    def write(self, url, value, revision=None, *, create=False):
        payload = encode(value, self.key)
        if len(payload) > MAX_BYTES:
            raise ValueError("Encrypted snapshot exceeds the existing private storage limit")
        with connect(url, method="PUT", bearer=self.writer, data=payload, revision=revision, create=create) as response:
            saved = response.headers.get("X-Sync-Revision")
            if not saved:
                raise ValueError("Private write did not return a revision")
            return saved


def latest_quotes():
    with connect(PRICES) as response:
        raw = json.load(response)
    stamps = {item["Date"] for item in raw}
    if len(stamps) != 1 or not re.fullmatch(r"\d{7}", next(iter(stamps))):
        raise ValueError("TWSE quotes have inconsistent dates")
    stamp = next(iter(stamps))
    day = date(int(stamp[:3]) + 1911, int(stamp[3:5]), int(stamp[5:]))
    if day > datetime.now(ZoneInfo("Asia/Taipei")).date():
        raise ValueError("TWSE quotes are dated in the future")
    fields = ["證券代號", "證券名稱", "開盤", "最高", "最低", "收盤", "成交股數", "成交金額"]
    columns = ("Code", "Name", "OpeningPrice", "HighestPrice", "LowestPrice", "ClosingPrice",
               "TradeVolume", "TradeValue")
    rows = [[item[column] for column in columns] for item in raw if listed(item["Code"])]
    if len({row[0] for row in rows}) != len(rows):
        raise ValueError("Duplicate TWSE stock codes")
    data = quotes({"date": day.strftime("%Y%m%d"), "fields": fields, "data": rows}, day, "TWSE")
    if len(data) < 900 or not ETFS <= data.keys():
        raise ValueError("Official price coverage is insufficient")
    return day.isoformat(), data


class FinMind:
    def __init__(self, token):
        if not token:
            raise ValueError("Set FINMIND_TOKEN using a registered free account")
        self.token = token
        self.next_request = 0

    def get(self, dataset, code, day):
        url = API + "?" + urlencode(dict(dataset=dataset, data_id=code, start_date=day, end_date=day))
        for attempt in range(3):
            time.sleep(max(0, self.next_request - time.monotonic()))
            # At most 300/hour here plus 277/hour in the serial inventory workflow.
            self.next_request = time.monotonic() + 12
            try:
                with connect(url, bearer=self.token) as response:
                    body = json.load(response)
                if str(body.get("status")) in {"402", "429"}:
                    raise Paused("FinMind quota reached")
                if str(body.get("status")) != "200" or not isinstance(body.get("data"), list):
                    raise ValueError(f"FinMind rejected the {dataset} request")
                rows = body["data"]
                if any(row.get("date") != day or row.get("stock_id") != code for row in rows):
                    raise ValueError(f"Unexpected date or stock code in {dataset}")
                return rows
            except HTTPError as error:
                if error.code in {402, 429}:
                    raise Paused("FinMind quota reached") from None
                if error.code < 500 or attempt == 2:
                    raise
            except (URLError, TimeoutError):
                if attempt == 2:
                    raise
        raise AssertionError("unreachable")


def flows(rows, volume):
    source = {row["name"]: row for row in rows}
    if len(source) != len(rows):
        raise ValueError("Duplicate institutional categories")
    foreign = source.get("Foreign_Investor")
    if foreign is None:
        return {}
    buy, sell = whole(foreign["buy"]), whole(foreign["sell"])
    if max(buy, sell) > volume:
        return {}
    out = {"foreignBuy": buy, "foreignSell": sell}
    if "Investment_Trust" in source:
        out["trustBuy"] = whole(source["Investment_Trust"]["buy"])
    if {"Dealer_self", "Dealer_Hedging"} <= source.keys():
        out["dealerBuy"] = sum(whole(source[name]["buy"]) for name in ("Dealer_self", "Dealer_Hedging"))
    return out


def holding(rows):
    if not rows:
        return {}
    if len(rows) != 1:
        raise ValueError("Duplicate external investor holding rows")
    ratio = float(rows[0]["ForeignInvestmentSharesRatio"])
    if not math.isfinite(ratio) or not 0 <= ratio <= 100:
        raise ValueError("Invalid external investor holding ratio")
    return {"holdingPct": ratio, "holdingShares": whole(rows[0]["ForeignInvestmentShares"])}


def stock_dates(history):
    return sorted({row["date"] for stock in history.values() for row in stock["rows"]})


def merge_day(history, daily):
    for code, quote in daily.items():
        row = {key: value for key, value in quote.items() if key not in {"market", "name"}}
        stock = history.setdefault(code, {"name": quote["name"], "rows": []})
        by_day = {item["date"]: item for item in stock["rows"]}
        by_day[row["date"]] = {**by_day.get(row["date"], {}), **row}
        stock.update(name=quote["name"], rows=[by_day[day] for day in sorted(by_day)])
    cutoff = stock_dates(history)[-RETAIN_DAYS:]
    days = set(cutoff)
    result = {}
    for code, stock in history.items():
        rows = [row for row in stock["rows"] if row["date"] in days]
        if rows:
            result[code] = {**stock, "rows": rows}
    return result


def coverage(stage):
    daily = {}
    with_holdings = 0
    for code, quote in stage["prices"].items():
        flow = stage["flow"].get(code)
        if not flow:
            continue
        shares = stage["holding"].get(code, {})
        daily[code] = {**quote, **flow, **shares}
        with_holdings += shares.get("holdingPct") is not None
    total = len(stage["prices"])
    print(f'{stage["day"]}: matched {len(daily)}/{total}; holdings {with_holdings}/{total}', flush=True)
    minimum_count = math.ceil(total * MIN_COVERAGE)
    complete = (len(daily) >= minimum_count and with_holdings >= minimum_count
                and all(daily.get(code, {}).get("holdingPct") is not None for code in SAMPLES))
    if not complete:
        return None
    # Never publish a partial symbol as a complete ranking input.
    return {code: row for code, row in daily.items() if row.get("holdingPct") is not None}


def collect(stage, finmind, checkpoint, deadline):
    pending = [code for code in sorted(stage["prices"])
               if not stage["flow"].get(code) or not stage["holding"].get(code)]
    try:
        for index, code in enumerate(pending):
            if time.monotonic() > deadline:
                raise Paused("Runner time budget reached")
            if not stage["flow"].get(code):
                stage["flow"][code] = flows(finmind.get(FLOW, code, stage["day"]),
                                            stage["prices"][code]["volume"])
            if stage["flow"][code] and not stage["holding"].get(code):
                stage["holding"][code] = holding(finmind.get(HOLDING, code, stage["day"]))
            if (index + 1) % 100 == 0:
                checkpoint()
                print(f"Checked {index + 1}/{len(pending)} remaining symbols", flush=True)
    finally:
        checkpoint()


def update_day(store, finmind, day, prices, previous, download_deadline):
    stage, _ = store.read(STAGE)
    if stage is None or stage["day"] <= previous:
        if day <= previous:
            print(f"Latest official quote date {day}; private snapshot already through {previous}.")
            return
        stage = {"day": day, "prices": prices, "flow": {}, "holding": {}}
    print(f'Resuming private daily dataset for {stage["day"]}', flush=True)
    checkpoint = lambda: store.write(STAGE, stage)
    pause = None
    try:
        collect(stage, finmind, checkpoint, download_deadline)
    except Paused as error:
        pause = error
    daily = coverage(stage)
    if daily is None:
        print(f"{pause or 'Coverage below threshold'}; checkpoint saved for the next retry.", flush=True)
        return

    # Re-read after collection so a manual upload while the job ran is retained.
    history, revision = store.read(SYNC)
    if stage["day"] <= stock_dates(history)[-1]:
        print("This date was already published while the update ran.")
        return
    merged = merge_day(history, daily)
    new_revision = store.write(SYNC, merged, revision)
    deadline = time.monotonic() + 85
    while True:
        verified, current = store.read(SYNC)
        if current == new_revision and verified == merged:
            print(f'Published and verified {stage["day"]}: {len(daily)} securities, {len(stock_dates(verified))} sessions.')
            return stage["day"]
        if time.monotonic() >= deadline:
            raise RuntimeError("Private write accepted but encrypted read-back could not be verified yet")
        time.sleep(10)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify", action="store_true", help="Sample three symbols without writing")
    args = parser.parse_args()
    store = PrivateStore(os.environ.get("PRIVATE_LISTED_SYNC_CODE", "").strip())
    finmind = FinMind(os.environ.get("FINMIND_TOKEN", "").strip())
    day, prices = latest_quotes()
    history, _ = store.read(SYNC)
    previous = stock_dates(history)[-1]
    if args.verify:
        for code in sorted(SAMPLES):
            flow = flows(finmind.get(FLOW, code, day), prices[code]["volume"])
            ownership = holding(finmind.get(HOLDING, code, day))
            if not flow or not ownership:
                raise ValueError(f"{day} missing matching flows or holdings for {code}")
        print(f"{day} checked 3 TWSE price, FinMind flow and holding matches. Private date {previous}; read only.")
        return
    del history
    download_deadline = time.monotonic() + 5.5 * 3600
    completed = update_day(store, finmind, day, prices, previous, download_deadline)
    if completed and completed < day and time.monotonic() < download_deadline:
        update_day(store, finmind, day, prices, completed, download_deadline)


if __name__ == "__main__":
    try:
        main()
    except Paused as error:
        raise SystemExit(str(error)) from None
