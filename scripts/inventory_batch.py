"""Run one time-bounded batch with encrypted, shard-isolated SQLite checkpoints."""
from contextlib import closing
from datetime import datetime, timedelta
import base64
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from inventory import START, FEEDS, DownloadPaused, dataset_rows, db_at, issuer_directory, normalise

GROUPS = 24
OTC_OFFSET = GROUPS
BOOTSTRAP_END = "2026-12-01"
HOST = "https://foreign-cost-radar.pages.dev/api/private-listed-sync"
MAX_BYTES = 16 * 1024 * 1024


class Archive:
    def __init__(self, token):
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            raise ValueError("INVENTORY_ARCHIVE_TOKEN 格式錯誤")
        self.token = token
        key = HKDF(algorithm=hashes.SHA256(),length=32,salt=None,
                   info=b"fcr/inventory/archive/v1").derive(base64.urlsafe_b64decode(token+"="))
        self.cipher = AESGCM(key)

    def request(self, group, method, body=None, progress=None):
        headers = {"Authorization": "Bearer " + self.token, "Cache-Control": "no-store",
                   "User-Agent": "ForeignCostRadar-Inventory/1.0",
                   "Accept": "application/octet-stream"}
        if progress is not None:
            headers["Content-Type"] = "application/octet-stream"
            headers["X-Archive-Progress"] = progress
        url = f"{HOST}?dataset=inventory-archive&group={group:02}"
        if method=="HEAD":
            url += "&meta=1"
        request = Request(url, data=body, headers=headers, method="GET" if method=="HEAD" else method)
        for attempt in range(3):
            try:
                with urlopen(request, timeout=45) as response:
                    return response.headers, response.read(MAX_BYTES + 1)
            except HTTPError as error:
                if error.code == 404 and method != "PUT":
                    return {}, b""
                if error.code in {401,403,404,413,503} or attempt == 2:
                    text = error.read(4096).decode("utf-8","replace").lower()
                    detail = next((name for key,name in (
                        ("origin denied","Worker 拒絕 Origin"),
                        ("invalid pairing code","Worker 拒絕 Token"),
                        ("cf-chl","Cloudflare Edge 挑戰"),
                        ("attention required","Cloudflare Edge 封鎖"),
                        ("error 1010","Cloudflare Edge 客戶端規則"),
                        ("egress","Runner 網路規則"),
                        ("proxy","Proxy 網路規則"),
                    ) if key in text),"回應來源未確認")
                    raise RuntimeError(f"私人回補儲存 {method} HTTP {error.code}（{detail}）") from None
            except (TimeoutError, OSError):
                if attempt == 2:
                    raise RuntimeError(f"私人回補儲存 {method} 連線失敗") from None
            time.sleep(2 ** (attempt+1))

    def open(self, group, path):
        _, blob = self.request(group,"GET")
        if not blob:
            return
        if len(blob)>MAX_BYTES or len(blob)<30 or blob[0]!=2:
            raise ValueError("無法辨識歷史回補存檔")
        compressed = self.cipher.decrypt(blob[1:13],blob[13:],f"group:{group:02}".encode())
        path.write_bytes(gzip.decompress(compressed))

    def save(self, group, db, path, progress):
        with closing(sqlite3.connect(path)) as snapshot:
            db.backup(snapshot)
            result = snapshot.execute("PRAGMA quick_check").fetchone()[0]
            if result != "ok":
                raise ValueError("SQLite 存檔未通過完整性檢查")
        nonce = os.urandom(12)
        blob = b"\x02"+nonce+self.cipher.encrypt(
            nonce,gzip.compress(path.read_bytes()),f"group:{group:02}".encode())
        if len(blob)>MAX_BYTES:
            raise ValueError("本批加密存檔超過容量上限")
        self.request(group,"PUT",blob,progress)
        return hashlib.sha256(blob).digest()

    def verify_saved(self, group, expected, path):
        for attempt in range(7):
            _, blob = self.request(group,"GET")
            if blob and hashlib.sha256(blob).digest()==expected:
                compressed = self.cipher.decrypt(blob[1:13],blob[13:],f"group:{group:02}".encode())
                path.write_bytes(gzip.decompress(compressed))
                with closing(sqlite3.connect(path)) as restored:
                    result = restored.execute("PRAGMA quick_check").fetchone()[0]
                    counts = {t:restored.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                              for t in ("price","flow","holding")}
                if result!="ok" or min(counts.values())==0:
                    raise RuntimeError("雲端 SQLite 驗證失敗")
                print("雲端往返驗證成功",json.dumps(counts),flush=True)
                return
            if attempt<6:
                time.sleep(15)
        raise RuntimeError("雲端重新讀取後仍未取得相同存檔")


def progress_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS backfill_progress(
        ticker TEXT PRIMARY KEY, name TEXT NOT NULL, listed TEXT NOT NULL,
        through_day TEXT, attempted_at TEXT NOT NULL DEFAULT ''
    )""")
    db.commit()


def choose_group(archive, directory, target, offset=0):
    groups = [[] for _ in range(GROUPS)]
    for code in sorted(directory):
        groups[int(code)%GROUPS].append(code)
    pending = []
    for group,codes in enumerate(groups, start=offset):
        if not codes:
            continue
        headers,_ = archive.request(group,"HEAD")
        raw = headers.get("X-Archive-Progress","")
        through,sep,count = raw.partition("/")
        if not sep or through<target or count!=str(len(codes)):
            pending.append((int(headers.get("X-Sync-Updated","0")),group,codes))
    if pending:
        _,group,codes = min(pending)
        return group,codes
    return None


def market_progress(archive, directory, offset=0):
    eligible = {code for code, (_, listed) in directory.items() if listed<=BOOTSTRAP_END}
    saved = set()
    with TemporaryDirectory() as tmp:
        for group in sorted({offset + int(code)%GROUPS for code in eligible}):
            path = Path(tmp)/f"group-{group:02}.sqlite"
            archive.open(group,path)
            if not path.exists():
                continue
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
                saved.update(code for code, in db.execute(
                    "SELECT ticker FROM backfill_progress WHERE through_day>=?",(BOOTSTRAP_END,)
                ) if code in eligible and offset + int(code)%GROUPS==group)
    return len(saved),len(eligible)


def report_progress(archive, directory, offset=0):
    saved,total = market_progress(archive,directory,offset)
    if not total:
        raise ValueError("沒有可用的回補名單")
    percent = f"{100*saved/total:.2f}%"
    market = '上櫃' if offset else '上市'
    print(f"{market}回補進度 {percent}（{saved:,} / {total:,} 檔）",flush=True)
    if summary_path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary_path,"a",encoding="utf-8") as summary:
            summary.write(f"## {market}五年歷史回補\n\n**{percent} · {saved:,} / {total:,} 檔**\n\n"
                          f"以已寫入私人雲端、初次回補涵蓋至 {BOOTSTRAP_END} 的股票計算。"
                          "單日缺漏及網站排行驗證有另外的進度。\n")


def latest_ready_day(deadline):
    now = datetime.now(ZoneInfo("Asia/Taipei"))
    cutoff = now.date() if now.hour>=22 else now.date()-timedelta(days=1)
    if cutoff.isoformat()<=BOOTSTRAP_END:
        return BOOTSTRAP_END
    with closing(db_at(":memory:")) as db:
        candidates = sorted({row["date"] for row in dataset_rows(
            db,"TaiwanStockTradingDate",deadline=deadline) if BOOTSTRAP_END<row["date"]<=cutoff.isoformat()})
        for day in reversed(candidates[-3:]):
            holdings = dataset_rows(db,"TaiwanStockShareholding","2330",day,day,deadline=deadline)
            if any(row.get("date")==day for row in holdings):
                return day
    return BOOTSTRAP_END


def process_group(archive, group, codes, directory, target, deadline, *, smoke=False):
    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        active = base/"active.sqlite"
        archive.open(group,active)
        with closing(db_at(active)) as db:
            progress_table(db)
            with db:
                db.executemany("""INSERT INTO backfill_progress(ticker,name,listed)
                    VALUES (?,?,?) ON CONFLICT(ticker) DO UPDATE SET name=excluded.name,listed=excluded.listed""",
                    ((code,*directory[code]) for code in codes))
            requested = set(codes)
            queue = [(code,listed,through) for code,listed,through in db.execute("""
                SELECT ticker,listed,through_day FROM backfill_progress
                WHERE through_day IS NULL OR through_day<? ORDER BY attempted_at,ticker
                """,(target,)) if code in requested]
            failures = 0
            verified_symbol = False
            def checkpoint():
                dates = {code:day for code,day in db.execute("SELECT ticker,through_day FROM backfill_progress")}
                oldest = min(dates.get(code) or "0000-00-00" for code in codes)
                done = sum((dates.get(code) or "")>=target for code in codes)
                digest = archive.save(group,db,base/"checkpoint.sqlite",f"{oldest}/{len(codes)}")
                print(json.dumps({"group":group,"downloadedThrough":oldest,"target":target,
                                  "ready":done,"symbols":len(codes),"deferred":failures},ensure_ascii=False),flush=True)
                return digest
            try:
                for i,(code,listed,through) in enumerate(queue):
                    if i and i%12==0:
                        checkpoint()
                    with db:
                        db.execute("UPDATE backfill_progress SET attempted_at=? WHERE ticker=?",
                                   (datetime.now(ZoneInfo("UTC")).isoformat(),code))
                    start = max(START,listed)
                    if through:
                        start=max(start,(datetime.fromisoformat(through).date()+timedelta(days=1)).isoformat())
                    if start>target:
                        with db:
                            db.execute("UPDATE backfill_progress SET through_day=? WHERE ticker=?",(target,code))
                        continue
                    try:
                        downloads = [dataset_rows(db,feed,code,start,target,deadline=deadline) for feed in FEEDS]
                        if (not through and not downloads[0]) or (downloads[0] and any(not rows for rows in downloads[1:3])):
                            with db:
                                db.execute("DELETE FROM request WHERE ticker=? AND start=? AND end=? AND row_count=0",(code,start,target))
                            failures += 1
                            print(f"{code} 核心報表未齊，本次稍後補抓",flush=True)
                            continue
                        normalise(db,code,start,target,downloads)
                        with db:
                            db.execute("UPDATE backfill_progress SET through_day=? WHERE ticker=?",(target,code))
                            db.execute("DELETE FROM request WHERE ticker=? AND dataset IN (?,?,?)",(code,*FEEDS[:3]))
                        if smoke and all(downloads[:3]):
                            verified_symbol = True
                            print(f"首批 {code} 已取得三項核心報表",flush=True)
                            break
                    except DownloadPaused:
                        raise
                    except (ValueError, KeyError, RuntimeError) as error:
                        failures += 1
                        print(f"{code} 個股資料暫緩：{type(error).__name__}",flush=True)
            except DownloadPaused as pause:
                print(pause,flush=True)
            finally:
                digest = checkpoint()
            if smoke:
                if not verified_symbol:
                    raise RuntimeError("首批未取得可驗證的個股資料")
                archive.verify_saved(group,digest,base/"roundtrip.sqlite")


def main():
    token = os.environ.get("INVENTORY_ARCHIVE_TOKEN")
    if not token:
        print("等待專用的 INVENTORY_ARCHIVE_TOKEN 授權")
        return
    archive = Archive(token)
    smoke = os.environ.get("INVENTORY_VERIFY_ONE")=="true"
    deadline = time.monotonic()+(5 if smoke else 43)*60
    otc = os.environ.get("INVENTORY_MARKET") == "otc"
    offset = OTC_OFFSET if otc else 0
    directory = issuer_directory(otc=otc)
    if os.environ.get("INVENTORY_PROGRESS_ONLY")=="true":
        report_progress(archive,directory,offset)
        return
    target = BOOTSTRAP_END
    batch = choose_group(archive,directory,target,offset)
    if batch is None:
        target = latest_ready_day(deadline)
        batch = choose_group(archive,directory,target,offset)
    if batch is None:
        print("所有分組已取得可用的最新交易日")
    else:
        process_group(archive,*batch,directory,target,deadline,smoke=smoke)
    report_progress(archive,directory,offset)


if __name__=="__main__":
    try:
        main()
    except Exception as error:
        print(f"回補未完成：{error}",file=sys.stderr)
        sys.exit(1)
