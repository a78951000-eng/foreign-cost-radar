import base64
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cryptography.exceptions import InvalidTag
from inventory import FEEDS, DownloadPaused, db_at
from inventory_batch import Archive, choose_group, market_progress, process_group


class InMemoryArchive(Archive):
    def __init__(self):
        super().__init__(base64.urlsafe_b64encode(b"t"*32).decode().rstrip("="))
        self.saved = {}
    def request(self, group, method, body=None, progress=None):
        if method=="PUT":
            self.saved[group]=({"X-Archive-Progress":progress,"X-Sync-Updated":str(group+1)},body)
            return {},b""
        headers,blob=self.saved.get(group,({},b""))
        return headers,blob if method=="GET" else b""


class BatchRunTests(unittest.TestCase):
    def test_resume_and_append(self):
        archive=InMemoryArchive()
        codes=["1303","1327"]
        roster={code:(code,"2021-12-02") for code in codes}
        end="2026-12-01"
        seen=[]
        interrupt=True
        def fetch(db, feed, code, start, end, **_):
            seen.append((feed,code,start))
            if interrupt and code==codes[1]:
                raise DownloadPaused("test pause")
            common={"date":end,"stock_id":code}
            if feed==FEEDS[0]:
                return [dict(common,close=10,Trading_Volume=100,Trading_money=1000)]
            if feed==FEEDS[1]:
                return [dict(common,buy=2,sell=1,name="Foreign_Investor")]
            if feed==FEEDS[2]:
                return [dict(common,ForeignInvestmentShares=75,ForeignInvestmentSharesRatio=3)]
            return []
        group=int(codes[0])%24
        with patch("inventory_batch.dataset_rows",fetch):
            self.assertEqual(choose_group(archive,roster,end),(group,codes))
            process_group(archive,group,codes,roster,end,9999999)
            self.assertEqual(archive.saved[group][0]["X-Archive-Progress"],"0000-00-00/2")
            self.assertEqual(market_progress(archive,roster),(1,2))
            self.assertEqual(market_progress(archive,{**roster,"1304":("New","2026-12-02")}),(1,2))
            interrupt=False
            seen.clear()
            process_group(archive,group,codes,roster,end,9999999,smoke=True)
            self.assertEqual({code for _,code,_ in seen},{codes[1]})
            self.assertEqual(archive.saved[group][0]["X-Archive-Progress"],end+"/2")
            self.assertIsNone(choose_group(archive,roster,end))
            self.assertEqual(market_progress(archive,roster),(2,2))
            process_group(archive,group,codes,roster,"2026-12-02",9999999)
        with TemporaryDirectory() as directory:
            path=Path(directory)/"state.sqlite"
            archive.open(group,path)
            with closing(db_at(path)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM price").fetchone()[0],4)
                self.assertEqual(db.execute("SELECT MIN(day),MAX(day) FROM price").fetchone(),
                                 ("2026-12-01","2026-12-02"))
            archive.saved[0 if group else 1]=archive.saved[group]
            with self.assertRaises(InvalidTag):
                archive.open(0 if group else 1,path)


if __name__=="__main__":
    unittest.main()
