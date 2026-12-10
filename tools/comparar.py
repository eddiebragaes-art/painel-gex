"""Teste: roda o script ORIGINAL da equipe e o cálculo do painel no MESMO momento
e mostra lado a lado, junto com os níveis fixados às 8:45 NY."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, pandas as pd, yfinance as yf
from scipy.stats import norm
from datetime import datetime, timezone
import gex as painel

# ---------- script original (cópia fiel do niveles_tv.py, sem o clip) ----------
ACTIVOS = {"US500": ("SPY", "^GSPC"), "NAS100": ("QQQ", "NQ=F"), "US30": ("DIA", "^DJI"), "US2000": ("IWM", "^RUT"),
           "XAUUSD": ("GLD", "GC=F"), "XAGUSD": ("SLV", "SI=F"), "WTI": ("USO", "CL=F"),
           "BTCUSDT": ("IBIT", "BTC-USD"), "ETHUSDT": ("ETHA", "ETH-USD")}
R = 0.042
def griegas_bs(S, K, T, r, sigma):
    if T <= 0 or sigma <= 0: return 0.0, 0.0, 0.0
    sqrtT = np.sqrt(T); d1 = (np.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * sqrtT); d2 = d1 - sigma * sqrtT
    pdf_d1 = norm.pdf(d1); gamma = pdf_d1 / (S * sigma * sqrtT); vanna = -pdf_d1 * (d2 / sigma)
    charm = -pdf_d1 * ((2 * r * T - d2 * sigma * sqrtT) / (2 * T * sigma * sqrtT))
    return gamma, vanna, charm
def original(nombre, etf_tk, ref_tk):
    etf = yf.Ticker(etf_tk); ref = yf.Ticker(ref_tk)
    S = float(etf.history(period="5d")["Close"].dropna().iloc[-1])
    precio_ref = float(ref.history(period="5d")["Close"].dropna().iloc[-1])
    ratio = precio_ref / S
    ahora = datetime.now(timezone.utc); datos = []
    rango = 0.05 if nombre in ["BTCUSDT", "ETHUSDT", "WTI", "XAGUSD"] else 0.025
    for exp_str in etf.options[:2]:
        exp_dt = datetime.strptime(exp_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        T = max((exp_dt - ahora).total_seconds() / (365.0 * 86400.0), 0.5 / 365.0)
        opt = etf.option_chain(exp_str)
        for signo, df in [(1, opt.calls), (-1, opt.puts)]:
            df = df.copy()
            oi = pd.to_numeric(df["openInterest"], errors="coerce").fillna(0)
            vol = pd.to_numeric(df["volume"], errors="coerce").fillna(0)
            iv_col = pd.to_numeric(df["impliedVolatility"], errors="coerce").fillna(0.20)
            df["peso"] = np.where(oi > 0, oi, vol); df["iv"] = np.where(iv_col > 0.01, iv_col, 0.20)
            df = df[(df["strike"] > S * (1 - rango)) & (df["strike"] < S * (1 + rango)) & (df["peso"] > 0)]
            for _, row in df.iterrows():
                K, w, iv = row["strike"], row["peso"], row["iv"]
                g, van, chm = griegas_bs(S, K, T, R, iv)
                datos.append({"strike": K, "gex": signo * g * w * 100 * (S ** 2) * 0.01})
    tot = pd.DataFrame(datos).groupby("strike").sum().reset_index()
    cw_k = float(tot.loc[tot["gex"].idxmax(), "strike"]); pw_k = float(tot.loc[tot["gex"].idxmin(), "strike"])
    tot["cum"] = tot["gex"].cumsum(); gf_k = float(tot.loc[tot["cum"].abs().idxmin(), "strike"])
    return dict(cw=cw_k * ratio, gf=gf_k * ratio, pw=pw_k * ratio, ratio=ratio, S=S, ref=precio_ref, k=(cw_k, gf_k, pw_k))

fixo = json.load(open(os.path.join(painel.PASTA, "niveis_dia.json"))).get("niveis", {})
print(f"Rodado em {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC\n")
linhas = []
for nome, (etf, ref_o) in ACTIVOS.items():
    o = original(nome, etf, ref_o)
    p = painel.procesar(nome, *painel.ACTIVOS[nome])
    f = fixo.get(nome, {})
    ratio_p = p["cw"] / o["k"][0] if o["k"][0] else 0
    linhas.append(dict(nome=nome, ref_o=ref_o, ref_p=painel.ACTIVOS[nome][1], o=o, p=p, f=f))
    print(f"{nome:8} ORIGINAL ({ref_o:8}) CW {o['cw']:10.2f} GF {o['gf']:10.2f} PW {o['pw']:10.2f} | strikes ETF {o['k']} ratio {o['ratio']:.4f}")
    print(f"{'':8} PAINEL AGORA ({painel.ACTIVOS[nome][1]:6}) CW {p['cw']:10.2f} GF {p['gf']:10.2f} PW {p['pw']:10.2f}")
    print(f"{'':8} PAINEL 8:45 FIXO       CW {f.get('cw', 0):10.2f} GF {f.get('gf', 0):10.2f} PW {f.get('pw', 0):10.2f}\n")
json.dump(linhas, open("/tmp/comparacao.json", "w"), default=str)
