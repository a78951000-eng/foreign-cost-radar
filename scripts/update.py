#!/usr/bin/env python3
"""Fetch public daily reports, retain validated paired market snapshots. No invented rows."""
import argparse, datetime as dt, gzip, json, pathlib, re, time, urllib.request, urllib.parse, math
from zoneinfo import ZoneInfo
from urllib.error import HTTPError, URLError
import csv, io
ROOT=pathlib.Path(__file__).resolve().parents[1]; RAW=ROOT/'archive'; SITE=ROOT/'site'/'data'
TW='https://www.twse.com.tw/rwd/zh/'; OTC='https://www.tpex.org.tw/www/zh-tw/'
PERIODS=(5,10,20,60,120)
def norm(x): return re.sub(r'[\s%％()]','',str(x)) .replace('（','').replace('）','')
def num(x):
 try:
  v=float(str(x).replace(',','').replace('%','').replace('％','').strip()); return v if math.isfinite(v) else None
 except (ValueError,TypeError): return None
def date_matches(j,d):
 s=str(j.get('date','')); digits=re.sub(r'\D','',s); return digits in {d.strftime('%Y%m%d'),f'{d.year-1911:03}{d.month:02}{d.day:02}'}
def fetch(base,path,params):
 url=base+path+'?'+urllib.parse.urlencode({**params,'response':'json'})
 for i in range(3):
  try:
   time.sleep(1.2); req=urllib.request.Request(url,headers={'User-Agent':'ForeignCostRadar/2.3 public daily reports','Accept':'application/json'}); 
   with urllib.request.urlopen(req,timeout=35) as res: return json.load(res)
  except Exception as e:
   if i==2: raise RuntimeError(f'{path}: {e}') from e
   time.sleep(3*(i+1))
def tables(j): return [j]+j.get('tables',[])
def table(j,keys):
 for t in tables(j):
  f=[norm(x) for x in t.get('fields',[])]; rows=t.get('data',[])
  if rows and all(any(k in x for x in f) for k in keys): return f,rows
 raise ValueError('報表缺少欄位 '+str(keys))
def idx(f,*keys):
 for key in keys:
  for i,x in enumerate(f):
   if key==x: return i
 for key in keys:
  for i,x in enumerate(f):
   if key in x: return i
 raise ValueError('欄位缺少 '+str(keys))
def quotes(j,d,market):
 if not date_matches(j,d): raise ValueError('行情日期不符或未公布')
 f,rows=table(j,['收盤','開盤','最高','最低','成交股數','成交金額'])
 ix=[idx(f,*k) for k in [('證券代號','代號','股票代號'),('證券名稱','名稱','股票名稱'),('開盤價','開盤'),('最高價','最高'),('最低價','最低'),('收盤價','收盤'),('成交股數',),('成交金額',)]]
 out={}
 for r in rows:
  c,n,*v=[r[i] for i in ix]; c=str(c).strip(); v=list(map(num,v))
  if not re.fullmatch(r'(?:[1-9]\d{3}|00\d{2,4}[A-Z]?)',c) or any(x is None for x in v): continue
  o,h,l,p,vol,amt=v
  if min(o,h,l,p,vol,amt)<=0 or h<max(o,l,p) or l>min(o,p): continue
  out[c]=dict(name=str(n).strip(),market=market,date=d.isoformat(),open=o,high=h,low=l,close=p,volume=int(vol),amount=int(amt))
 return out
def inst(j,d,market):
 if not date_matches(j,d): raise ValueError('法人日期不符或未公布')
 out={}
 if market=='TWSE':
  f,rows=table(j,['外陸資買進股數','投信買進股數','自營商買進股數']); indices=[idx(f,'證券代號'),idx(f,'外陸資買進股數不含外資自營商'),idx(f,'外陸資賣出股數不含外資自營商'),idx(f,'投信買進股數'),idx(f,'自營商買進股數自行買賣'),idx(f,'自營商買進股數避險')]
  for row in rows:
   c,*vals=[row[i] for i in indices]; b,s,t,a,h=map(num,vals)
   if all(x is not None and x>=0 for x in [b,s,t,a,h]): out[str(c).strip()]=dict(foreignBuy=b,foreignSell=s,trustBuy=t,dealerBuy=a+h)
 else:
  f,rows=table(j,['買進股數','賣出股數','買賣超股數'])
  if len(f)!=24 or not all('買進' in f[i] for i in [2,5,8,11,14,17,20]): raise ValueError('上櫃法人欄位格式變更')
  for row in rows:
   a=list(map(num,row[2:24]));
   if any(x is None for x in a): continue
   if any(a[i]-a[i+1]!=a[i+2] for i in range(0,21,3)) or a[14]+a[17]!=a[20] or a[2]+a[11]+a[20]!=a[21]: raise ValueError('上櫃法人加總驗證失敗')
   out[str(row[0]).strip()]=dict(foreignBuy=a[0],foreignSell=a[1],trustBuy=a[9],dealerBuy=a[18])
 return out
def holding(j,d):
 if not date_matches(j,d): raise ValueError('持股日期不符')
 f,rows=table(j,['持股比率']); ci=idx(f,'證券代號','股票代號','代號'); pi=idx(f,'全體外資持股比率','全體外資及陸資持股比率','僑外資及陸資持股比率','外資及陸資持股比率','僑外資及陸資持股比例','持股比率','持股比例'); out={}
 for row in rows:
  v=num(row[pi]);
  if v is not None and 0<=v<=100: out[str(row[ci]).strip()]=v
 return out
def margin(j,d,market):
 if not date_matches(j,d): raise ValueError('融資日期不符或未公布')
 if market=='TWSE':
  f,rows=table(j,['代號','現金償還','今日餘額','資券互抵'])
  if f[:7]!=['代號','名稱','買進','賣出','現金償還','前日餘額','今日餘額']:
   raise ValueError('上市融資欄位格式變更')
  ci,bi,si,pi=0,2,3,6
 else:
  f,rows=table(j,['資買','資賣','資餘額'])
  ci,bi,si,pi=[idx(f,k) for k in ('代號','資買','資賣','資餘額')]
 out={}
 for row in rows:
  code=str(row[ci]).strip()
  if not re.fullmatch(r'[1-9]\d{3}',code): continue
  buy,sell,balance=(num(row[i]) for i in (bi,si,pi))
  if all(v is not None and v>=0 and v.is_integer() for v in (buy,sell,balance)):
   out[code]=dict(marginBuy=int(buy)*1000,marginSell=int(sell)*1000,marginBalance=int(balance)*1000)
 if not out: raise ValueError('融資報表沒有有效資料')
 return out

TPEX_OPEN = 'https://www.tpex.org.tw/openapi/v1/'
TPEX_SOURCE = '僅上櫃｜櫃買中心資料，由金融監督管理委員會證券期貨局提供｜政府資料開放授權條款第1版'

def history_report(url,params):
 time.sleep(2.5)
 request=urllib.request.Request(url+'?'+urllib.parse.urlencode(params),headers={'User-Agent':'ForeignCostRadar/2.3'})
 for attempt in range(3):
  try:
   with urllib.request.urlopen(request,timeout=35) as response:
    return response.read().decode('utf-8-sig')
  except HTTPError as error:
   if error.code not in (500,502,503,504) or attempt==2:raise
  except (URLError,TimeoutError,ConnectionError):
   if attempt==2:raise
  time.sleep(10*(attempt+1))

def history_csv(path,day,**params):
 url='https://www.tpex.org.tw/web/stock/'+path
 roc=f'{day.year-1911:03}{day.month:02}{day.day:02}'
 report=history_report(url,{'l':'zh-tw','o':'data','d':f'{roc[:3]}/{roc[3:5]}/{roc[5:]}',**params})
 reader=csv.reader(io.StringIO(report))
 header=next(reader,[])
 rows=[row for row in reader if row]
 if not header or header[0]!='資料日期' or not rows or any(len(row)!=len(header) or row[0]!=roc for row in rows):
  raise ValueError(f'{day} {path} CSV 欄位或日期不符')
 return dict(date=day.strftime('%Y%m%d'),fields=header[1:],data=[row[1:] for row in rows])

def collect_tpex_history(day):
 query={'date':day.strftime('%Y/%m/%d'),'type':'EW','response':'json'}
 report=json.loads(history_report(OTC+'afterTrading/otc',query))
 if not date_matches(report,day) or report.get('stat')!='ok':
  raise ValueError(f'{day} 行情查詢失敗')
 if not any(t.get('data') for t in tables(report)):
  return None
 prices=quotes(report,day,'TPEX')
 trade_report=history_csv('3insti/DAILY_TradE/3itrade_hedge_result.php',day,se='EW',t='D')
 f,rows=table(trade_report,['外資及陸資不含外資自營商買進股數','投信買進股數','自營商買進股數'])
 keys=('代號','外資及陸資不含外資自營商買進股數','外資及陸資不含外資自營商賣出股數',
       '外資及陸資不含外資自營商買賣超股數','投信買進股數','自營商買進股數',
       '投信買賣超股數','自營商買賣超股數','三大法人買賣超股數合計')
 ci,*indices=[idx(f,k) for k in keys]
 trades={}
 for row in rows:
  buy,sell,net,trust,dealer,trust_net,dealer_net,total=(num(row[i]) for i in indices)
  if None in (buy,sell,net,trust,dealer,trust_net,dealer_net,total) or buy-sell!=net or min(buy,sell,trust,dealer)<0:
   continue
  trades[row[ci].strip()]=dict(foreignBuy=buy,foreignSell=sell,trustBuy=trust,dealerBuy=dealer,
                              trustNet=trust_net,dealerNet=dealer_net,institutionNet=total)
 holds=holding(history_csv('3insti/qfii/qfii_result.php',day),day)
 finance=margin(history_csv('margin_trading/margin_balance/margin_bal_result.php',day),day,'TPEX')
 return tpex_snapshot(day,prices,trades,holds,finance)

def backfill_tpex(count):
 today=dt.datetime.now(ZoneInfo('Asia/Taipei')).date()
 accepted=0
 for offset in range(count*2+14):
  day=today-dt.timedelta(days=offset)
  if day>=today or day.weekday()>=5:continue
  path=RAW/(day.isoformat()+'.json.gz')
  if path.exists():
   with gzip.open(path,'rt',encoding='utf-8') as file:snapshot=json.load(file)
   if snapshot.get('source')!=TPEX_SOURCE or set(snapshot.get('coverage',{}))!={'TPEX'}:
    raise ValueError(f'{day} 快照來源不符')
  else:
   snapshot=collect_tpex_history(day)
   if snapshot is None:
    print(f'{day} 無成交報表',flush=True)
    continue
   save_tpex_snapshot(path,snapshot)
  accepted+=1
  print(day,snapshot['coverage'],flush=True)
  if accepted==count:break
 if accepted!=count:raise ValueError(f'只取得 {accepted}/{count} 個交易日')
 build()

def open_report(endpoint):
 time.sleep(1.5)
 request=urllib.request.Request(TPEX_OPEN+endpoint,headers={'Accept':'application/json','User-Agent':'ForeignCostRadar/2.3'})
 try:
  with urllib.request.urlopen(request,timeout=35) as response:
   rows=json.load(response)
 except HTTPError as error:
  if error.code==429:
   raise RuntimeError('櫃買中心限流，本次停止，等待下一次排程') from error
  raise
 if not isinstance(rows,list) or not rows:
  raise ValueError(endpoint+' 未提供資料')
 dates={str(row['Date']) for row in rows}
 if len(dates)!=1 or not re.fullmatch(r'\d{7}',next(iter(dates))):
  raise ValueError(endpoint+' 報表日期不一致')
 roc=next(iter(dates))
 return dt.date(int(roc[:3])+1911,int(roc[3:5]),int(roc[5:])),rows

def collect_open_tpex(day,prices):
 reports={}
 for key,endpoint in (
  ('trades','tpex_3insti_daily_trading'),
  ('holding','tpex_3insti_qfii'),
 ):
  report_day,rows=open_report(endpoint)
  if report_day!=day:
   raise ValueError(f'{endpoint} 資料日期 {report_day} 尚未與行情 {day} 一致')
  reports[key]=rows
 fields=['代號','名稱','開盤','最高','最低','收盤','成交股數','成交金額']
 price_keys=('SecuritiesCompanyCode','CompanyName','Open','High','Low','Close','TradingShares','TransactionAmount')
 report_date=day.strftime('%Y%m%d')
 prices=quotes({'date':report_date,'fields':fields,'data':[[row[k] for k in price_keys] for row in prices]},day,'TPEX')
 trades={}
 for row in reports['trades']:
  code=row['SecuritiesCompanyCode'].strip()
  buy,sell,net,trust,dealer,total=(num(row[k]) for k in (
   'Foreign Investors include Mainland Area Investors (Foreign Dealers excluded)-Total Buy',
   ' Foreign Investors include Mainland Area Investors (Foreign Dealers excluded)-Total Sell',
   'Foreign Investors include Mainland Area Investors (Foreign Dealers excluded)-Difference',
   'SecuritiesInvestmentTrustCompanies-TotalBuy','Dealers-TotalBuy','TotalDifference',
  ))
  if None in (buy,sell,net,trust,dealer,total) or min(buy,sell,trust,dealer)<0 or buy-sell!=net:
   continue
  trades[code]=dict(foreignBuy=buy,foreignSell=sell,trustBuy=trust,dealerBuy=dealer,
                    trustNet=num(row['SecuritiesInvestmentTrustCompanies-Difference']),
                    dealerNet=num(row['Dealers-Difference']),institutionNet=total)
 holdings={}
 for row in reports['holding']:
  value=num(row['PercentageOfSharesOC/FMIHeld'])
  if value is not None and 0<=value<=100:
   holdings[row['SecuritiesCompanyCode'].strip()]=value
 margin_day,margin_rows=open_report('tpex_mainboard_margin_balance')
 if margin_day<day:
  finance_report=history_csv('margin_trading/margin_balance/margin_bal_result.php',day)
  print(f'{day} 融資融券改用經驗證的同日歷史報表，OpenAPI 日期 {margin_day}',flush=True)
 elif margin_day==day:
  margin_fields=['代號','資買','資賣','資餘額']
  margin_keys=('SecuritiesCompanyCode','MarginPurchase','MarginSales','MarginPurchaseBalance')
  finance_report={'date':report_date,'fields':margin_fields,'data':[[row[k] for k in margin_keys] for row in margin_rows]}
 else:
  raise ValueError(f'融資融券日期 {margin_day} 晚於行情 {day}')
 financing=margin(finance_report,day,'TPEX')
 return tpex_snapshot(day,prices,trades,holdings,financing)

def tpex_snapshot(day,prices,trades,holdings,financing):
 merged={}
 for code,price in prices.items():
  trade=trades.get(code)
  if not trade or max(trade['foreignBuy'],trade['foreignSell'])>price['volume']:continue
  row={**price,**trade,**financing.get(code,{})}
  if code in holdings:row['holdingPct']=holdings[code]
  merged[code]=row
 coverage=dict(quotes=len(prices),matched=len(merged),
               holding=sum('holdingPct' in row for row in merged.values()),
               margin=sum('marginBuy' in row for row in merged.values()))
 if len(merged)<250 or len(merged)<.75*len(prices) or not coverage['holding'] or not coverage['margin']:
  raise ValueError(f'上櫃資料涵蓋不足：{coverage}')
 return dict(date=day.isoformat(),stocks=merged,warnings=[],coverage={'TPEX':coverage},source=TPEX_SOURCE)

def save_tpex_snapshot(path,snapshot):
 temp=path.with_suffix('.tmp')
 with gzip.open(temp,'wt',encoding='utf-8') as file:
  json.dump(snapshot,file,ensure_ascii=False,separators=(',',':'),allow_nan=False)
 temp.replace(path)

BENCHMARK = 'benchmark-0050.json'

def collect_benchmark_0050(allow_latest):
 manifest_path=SITE/'manifest.json'
 if not manifest_path.exists():return
 manifest=json.loads(manifest_path.read_text(encoding='utf-8'))
 day=dt.date.fromisoformat(manifest['asof'])
 if not allow_latest and day!=dt.datetime.now(ZoneInfo('Asia/Taipei')).date():return
 path=SITE/BENCHMARK
 records=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
 if day.isoformat() in records:return
 url='https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL'
 rows=json.loads(history_report(url,{}))
 matches=[row for row in rows if row.get('Code')=='0050' and date_matches({'date':row.get('Date')},day)]
 if len(matches)!=1:
  print(f'{day} 0050 行情未公布或日期不符，等待下次更新',flush=True)
  return
 row=matches[0]
 opening,high,low,close=(num(row[key]) for key in ('OpeningPrice','HighestPrice','LowestPrice','ClosingPrice'))
 if None in (opening,high,low,close) or not 0<low<=min(opening,close)<=max(opening,close)<=high:
  raise ValueError('0050 價格欄位異常')
 records[day.isoformat()]=dict(open=opening,high=high,low=low,close=close)
 write(path,records)
 build()
 print(f'{day} 0050 基準價格已收錄',flush=True)

def update_open_tpex(allow_latest):
 today=dt.datetime.now(ZoneInfo('Asia/Taipei')).date()
 if not allow_latest and (RAW/(today.isoformat()+'.json.gz')).exists():
  print(f'{today} 已有完整快照，免補抓')
  return
 day,prices=open_report('tpex_mainboard_daily_close_quotes')
 if day>today:raise ValueError('行情日期晚於台灣今日')
 if not allow_latest and day!=today:
  print(f'{today} 尚無當日行情，公布的最新行情是 {day}')
  return
 path=RAW/(day.isoformat()+'.json.gz')
 if path.exists():
  print(f'{day} 已有完整快照')
  if not (SITE/'manifest.json').exists():build()
  return
 snapshot=collect_open_tpex(day,prices)
 RAW.mkdir(exist_ok=True)
 save_tpex_snapshot(path,snapshot)
 build()
 write(SITE/'update-status.json',{'attemptedAt':dt.datetime.now(dt.timezone.utc).isoformat(),'errors':[],'attempted':1})
 print(day,snapshot['coverage'],flush=True)
def collect(d):
 day=d.strftime('%Y%m%d'); roc=f'{d.year-1911}/{d.month:02}/{d.day:02}'; params={'date':day,'type':'ALLBUT0999'}; op={'date':d.strftime('%Y/%m/%d'),'type':'EW'}
 q=fetch(TW,'afterTrading/MI_INDEX',params); oq=fetch(OTC,'afterTrading/otc',op)
 result={}; warnings=[]; coverage={}
 for m,j,b,p,ip,qp in [('TWSE',q,TW,{'date':day,'selectType':'ALLBUT0999'},'fund/T86','fund/MI_QFIIS'),('TPEX',oq,OTC,{'date':d.strftime('%Y/%m/%d'),'type':'Daily','sect':'EW','id':''},'insti/dailyTrade','insti/qfii')]:
  price=quotes(j,d,m); trades=inst(fetch(b,ip,p),d,m)
  merged={c:{**r,**trades.get(c,{})} for c,r in price.items() if c in trades and trades[c]['foreignBuy']<=r['volume'] and trades[c]['foreignSell']<=r['volume']}
  if len(merged)<(450 if m=='TWSE' else 250) or len(merged)<.75*len(price): raise ValueError(f'{m} 涵蓋不足: {len(merged)}/{len(price)}')
  if qp:
   try:
    h=holding(fetch(b,qp,p if m=='TWSE' else {'date':d.strftime('%Y/%m/%d')}),d)
    for c,r in merged.items():
     if c in h:r['holdingPct']=h[c]
   except Exception as e:warnings.append(m+' 持股：'+str(e))
  else:
   warnings.append('TPEX 歷史持股端點尚待確認；不以買賣超推估比例')
  try:
   mp,mp_args=('marginTrading/MI_MARGN',{'date':day,'selectType':'ALL'}) if m=='TWSE' else ('margin/balance',{'date':d.strftime('%Y/%m/%d')})
   financing=margin(fetch(b,mp,mp_args),d,m)
   for c,r in merged.items():
    if c in financing: r.update(financing[c])
  except Exception as e: warnings.append(m+' 融資：'+str(e))
  coverage[m]={"quotes":len(price),"matched":len(merged),"holding":sum("holdingPct" in r for r in merged.values()),"margin":sum("marginBuy" in r for r in merged.values())}; result.update(merged)
 return {'date':d.isoformat(),'stocks':result,'warnings':warnings,'coverage':coverage}
def write(path,obj):
 path.parent.mkdir(parents=True,exist_ok=True); path.write_text(json.dumps(obj,ensure_ascii=False,separators=(',',':'),allow_nan=False),encoding='utf-8')
def ema(values,n):
 out=[]; seed=[]; prev=None
 for v in values:
  if v is None: seed=[]; prev=None; out.append(None); continue
  if prev is None:
   seed.append(v)
   if len(seed)==n: prev=sum(seed)/n; seed=[]
  else: prev+=(v-prev)*2/(n+1)
  out.append(prev)
 return out

def features(rs,days):
 rm={r['date']:r for r in rs}; rows=[rm.get(d) for d in days]
 closes=[r['close'] if r else None for r in rows]
 a,b=ema(closes,12),ema(closes,26); dif=[x-y if x is not None and y is not None else None for x,y in zip(a,b)]; sig=ema(dif,9); hist=[x-y if x is not None and y is not None else None for x,y in zip(dif,sig)]; out={}
 for i,r in enumerate(rows):
  if not r: continue
  last=rows[max(0,i-2):i+1]; B=all(v['foreignBuy']>v['foreignSell'] for v in last) if len(last)==3 and all(v is not None for v in last) else None
  C=hist[i-1]<=0 and hist[i]>0 if i and hist[i-1] is not None and hist[i] is not None else None
  h=r.get('holdingPct'); ph=rows[i-1].get('holdingPct') if i and rows[i-1] else None; D=h>ph if h is not None and ph is not None else None
  w=closes[max(0,i-19):i+1]; E=r['close']>sum(w)/20 if len(w)==20 and all(v is not None for v in w) else None
  F=False if B is False or C is False else True if B is True and C is True else None
  out[r['date']]=dict(A=True,B=B,C=C,D=D,E=E,F=F)
 return out

def build():
 from collections import defaultdict
 days=[]; stocks=defaultdict(list); warnings=[]; daily_coverage={}
 for path in sorted(RAW.glob('*.json.gz')):
  with gzip.open(path,'rt',encoding='utf-8') as f: j=json.load(f)
  days.append(j['date']); warnings=j.get('warnings',[]); daily_coverage[j['date']]=j.get('coverage',{})
  for c,r in j['stocks'].items(): stocks[c].append(r)
 if not days: raise RuntimeError('尚無通過驗證的真實資料，停止發布')
 # per-stock daily data plus lightweight catalog; all rankings computed from historical universe, not today's survivors.
 catalog={}; ranks={f'{p}-{s}':defaultdict(list) for p in PERIODS for s in ('all','stocks','holding')}; dayindex={d:i for i,d in enumerate(days)}; coverage={p:defaultdict(int) for p in PERIODS}; holding_coverage={p:defaultdict(int) for p in PERIODS}; rowmaps={}; flagmaps={}
 for c,rs in stocks.items():
  meta=rs[-1]; clean=[{k:v for k,v in r.items() if k not in ('name','market')} for r in rs]; rowmaps[c]={r['date']:r for r in clean}; write(SITE/'stocks'/f'{c}.json',{'name':meta['name'],'market':meta['market'],'rows':clean}); catalog[c]={'name':meta['name'],'market':meta['market'],'rows':[clean[-1]]}
  flagmaps[c]=features(clean,days)
  prefix=[0.]; qty=[0.]; net=[0.]
  for r in rs: prefix.append(prefix[-1]+r['amount']/r['volume']*r['foreignBuy']); qty.append(qty[-1]+r['foreignBuy']); net.append(net[-1]+r['foreignBuy']-r['foreignSell'])
  ordinary=bool(re.fullmatch(r'[1-9]\d{3}',c))
  for i,r in enumerate(rs):
   holding=r.get('holdingPct')
   holding_eligible=ordinary and isinstance(holding,(int,float)) and 5<=holding<=50
   for p in PERIODS:
    if i+1<p or dayindex[r['date']]-dayindex[rs[i-p+1]['date']]!=p-1 or qty[i+1]<=qty[i+1-p]:continue
    coverage[p][r['date']]+=1; cost=(prefix[i+1]-prefix[i+1-p])/(qty[i+1]-qty[i+1-p]); higher=(cost/r['close']-1)*100
    if holding_eligible:holding_coverage[p][r['date']]+=1
    if higher<=0:continue
    item=dict(code=c,name=r['name'],close=r['close'],c=round(cost,6),diff=round(cost-r['close'],6),higher=round(higher,6),n=net[i+1]-net[i+1-p],holdingPct=r.get('holdingPct'))
    ranks[f'{p}-all'][r['date']].append(item)
    if ordinary:ranks[f'{p}-stocks'][r['date']].append(item)
    if holding_eligible:ranks[f'{p}-holding'][r['date']].append(item)
 benchmark_path=SITE/BENCHMARK
 benchmark=json.loads(benchmark_path.read_text(encoding='utf-8')) if benchmark_path.exists() else rowmaps.get('0050',{})
 for key,bydate in ranks.items():
  history=[]; prev={}; streak={}; p=int(key.split('-')[0]); scope=key.split('-')[1]
  for d in days:
   ordered=sorted(bydate.get(d,[]),key=lambda x:(-x['higher'],x['code'])); top=ordered[:10]; current={x['code']:i+1 for i,x in enumerate(top)}; streak={c:streak.get(c,0)+1 for c in current}
   for x in top:
    c=x['code']; x['move']=prev[c]-current[c] if c in prev else None; x['streak']=streak[c]; future={}; i=dayindex[d]; rm=rowmaps[c]
    x['flags']=flagmaps[c][d]; trades={}; bm=benchmark; x['path']=[rm[k]['close'] if k in rm else None for k in days[i+1:i+61]]; x['entryOpen']=rm.get(days[i+1],{}).get('open') if i+1<len(days) else None
    for h in (5,10,20,60):
     if i+h>=len(days): future[str(h)]=None;trades[str(h)]={'exitDate':None,'entry':None,'exit':None,'benchmark':None};continue
     entry=rm.get(days[i+1]); exit=rm.get(days[i+h]); future[str(h)]=round((exit['close']/entry['open']-1)*100,6) if entry and exit and entry['open']>0 else None
     be=bm.get(days[i+1]); bx=bm.get(days[i+h]); trades[str(h)]=dict(exitDate=days[i+h],entry=entry['open'] if entry else None,exit=exit['close'] if exit else None,benchmark=bx['close']/be['open'] if be and bx and be['open']>0 else None)
    x['returns']=future; x['trades']=trades
   eligible={'all':coverage[p][d],'holding':holding_coverage[p][d]}.get(scope)
   if scope=='holding':top=[{k:v for k,v in x.items() if k not in ('flags','trades','path','entryOpen')} for x in top]
   history.append({'date':d,'top':top,'qualifying':len(ordered),'eligible':eligible}); prev=current
  write(SITE/'ranks'/f'{key}.json',history)
 for scope in ('all','stocks'):
  (SITE/'ranks'/f'240-{scope}.json').unlink(missing_ok=True)
 unverified=[]; a=dt.date.fromisoformat(days[0]); end=dt.date.fromisoformat(days[-1]); known=set(days)
 while a<=end:
  if a.weekday()<5 and a.isoformat() not in known:unverified.append(a.isoformat())
  a+=dt.timedelta(days=1)
 write(SITE/'manifest.json',{'schemaVersion':23,'coverage':{'latest':daily_coverage.get(days[-1],{}),'unverified':unverified},'benchmark0050':{'days':len(benchmark),'latest':max(benchmark,default=None),'close':benchmark[max(benchmark)]['close'] if benchmark else None},'asof':days[-1],'first':days[0],'days':days,'catalog':catalog,'warnings':warnings,'source':j.get('source','TWSE / TPEx 官方日報')+'；未還原除權息','generated':dt.datetime.now(dt.timezone.utc).isoformat()})
def update_listed_quotes():
 url='https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL'
 rows=json.loads(history_report(url,{}))
 dates={str(row['Date']) for row in rows}
 if len(dates)!=1 or not re.fullmatch(r'\d{7}',next(iter(dates))):
  raise ValueError('上市日成交資料日期異常')
 roc=next(iter(dates))
 day=dt.date(int(roc[:3])+1911,int(roc[3:5]),int(roc[5:]))
 if day>dt.datetime.now(ZoneInfo('Asia/Taipei')).date():raise ValueError('上市行情日期晚於今日')
 path=SITE/'listed-quotes.json'
 if path.exists() and json.loads(path.read_text(encoding='utf-8'))['date']>=day.isoformat():return
 fields=['證券代號','證券名稱','開盤','最高','最低','收盤','成交股數','成交金額']
 columns=('Code','Name','OpeningPrice','HighestPrice','LowestPrice','ClosingPrice','TradeVolume','TradeValue')
 items=quotes(dict(date=day.strftime('%Y%m%d'),fields=fields,data=[[r[k] for k in columns] for r in rows]),day,'TWSE')
 items={code:row for code,row in items.items() if re.fullmatch(r'[1-9]\d{3}',code)}
 if len(items)<500:raise ValueError('上市股票日成交資料涵蓋不足')
 write(path,dict(date=day.isoformat(),quotes=items))
 print(f'{day} 上市股價 {len(items)} 檔',flush=True)

def main():
 ap=argparse.ArgumentParser(); ap.add_argument('--days',type=int,default=14); ap.add_argument('--limit',type=int,default=15); ap.add_argument('--build-only',action='store_true'); ap.add_argument('--tpex-open',action='store_true'); ap.add_argument('--allow-latest',action='store_true'); ap.add_argument('--backfill-tpex-30',action='store_true'); ap.add_argument('--backfill-tpex-150',action='store_true'); ap.add_argument('--listed-quotes',action='store_true'); a=ap.parse_args()
 if a.listed_quotes:
  update_listed_quotes()
  return
 RAW.mkdir(exist_ok=True)
 if a.backfill_tpex_30 or a.backfill_tpex_150:
  backfill_tpex(150 if a.backfill_tpex_150 else 30)
  return
 if a.tpex_open:
  update_open_tpex(a.allow_latest)
  try:
   collect_benchmark_0050(a.allow_latest)
  except (URLError,TimeoutError,ValueError) as error:
   print(f'::warning::0050 基準更新失敗：{error}',flush=True)
  return
 if not a.build_only:
  today=dt.datetime.now(ZoneInfo('Asia/Taipei')).date(); errors=[]; attempted=0
  for n in range(a.days):
   d=today-dt.timedelta(days=n); path=RAW/(d.isoformat()+'.json.gz')
   if d.weekday()>=5:continue
   if path.exists():
    with gzip.open(path,'rt',encoding='utf-8') as f:
     previous=json.load(f)
    if not previous.get('warnings') and all(
     previous.get('coverage',{}).get(m,{}).get(field,0)>0
     for m in ('TWSE','TPEX') for field in ('holding','margin')
    ):continue
   if attempted>=a.limit:break
   attempted+=1
   try:
    obj=collect(d)
    if path.exists():
     old_coverage=previous.get('coverage',{})
     if any(
      obj['coverage'][m][field] < old_coverage.get(m,{}).get(field,0)
      for m in ('TWSE','TPEX') for field in ('holding','margin')
     ):
      raise ValueError('補抓後資料涵蓋下降，保留既有快照')
    tmp=path.with_suffix('.tmp');
    with gzip.open(tmp,'wt',encoding='utf-8') as f:json.dump(obj,f,ensure_ascii=False,separators=(',',':'),allow_nan=False)
    tmp.replace(path)
    print(d,len(obj['stocks']),flush=True)
   except Exception as e:errors.append(f'{d}: {e}');print(errors[-1],flush=True)
  print('未取得日期（可能休市或錯誤，未補零）',errors,flush=True)
  write(SITE/'update-status.json',{'attemptedAt':dt.datetime.now(dt.timezone.utc).isoformat(),'errors':errors,'attempted':attempted})
 build()
if __name__=='__main__':main()
