from concurrent.futures import ThreadPoolExecutor
import datetime as dt, requests, yfinance as yf
UA={"User-Agent":"Mozilla/5.0"}
def yh(t,kw):
    try:
        h=yf.Ticker(t).history(**kw)["Close"].dropna()
        return f"YF {t} {kw} n={len(h)} {h.index[-1] if len(h) else ''} {h.iloc[-1] if len(h) else ''}"
    except Exception as e: return f"YF {t} {kw} ERRO {e!r}"[:300]
def dl(t):
    try:
        h=yf.download(t,period="7d",interval="5m",prepost=True,auto_adjust=False,progress=False,threads=False,multi_level_index=False)["Close"].dropna()
        return f"DL {t} n={len(h)} {h.index[-1] if len(h) else ''} {h.iloc[-1] if len(h) else ''}"
    except Exception as e: return f"DL {t} ERRO {e!r}"[:300]
def web(n,u):
    try:
        r=requests.get(u,headers=UA,timeout=15); return f"WEB {n} {r.status_code} {r.text[:900]!r}"
    except Exception as e: return f"WEB {n} ERRO {e!r}"[:300]
hoje=dt.date.today()
jobs=[]
with ThreadPoolExecutor(4) as ex:
    for t in ("NQ=F","GC=F","SI=F","CL=F","ES=F"):
        for kw in (dict(period="5d",interval="1d"),dict(period="1mo",interval="1d"),dict(period="5d",interval="15m"),dict(period="1d",interval="5m"),
                   dict(start=str(hoje-dt.timedelta(days=7)),interval="1d")):
            jobs.append(ex.submit(yh,t,kw))
    for t in ("NQH27.CME","GCG27.CMX","SIH27.CMX","CLG27.NYM"):
        jobs.append(ex.submit(yh,t,dict(period="5d",interval="1d")))
        jobs.append(ex.submit(yh,t,dict(period="5d",interval="15m")))
    for t in ("NQ=F","GC=F"): jobs.append(ex.submit(dl,t))
    jobs.append(ex.submit(web,"yahoo-chart","https://query1.finance.yahoo.com/v8/finance/chart/NQ=F?range=5d&interval=1d"))
    jobs.append(ex.submit(web,"stooq-l","https://stooq.com/q/l/?s=nq.f+gc.f+si.f+cl.f&f=sd2t2ohlcv&h&e=csv"))
    jobs.append(ex.submit(web,"stooq-d","https://stooq.com/q/d/l/?s=nq.f&i=d"))
    jobs.append(ex.submit(web,"cnbc","https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol?symbols=@NQ.1|@GC.1|@SI.1|@CL.1&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json"))
    for j in jobs: print(j.result(),flush=True)
