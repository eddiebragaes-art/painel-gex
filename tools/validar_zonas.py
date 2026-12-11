"""Valida as zonas GEX (Call Wall, Gamma Flip, Put Wall) no histórico, de graça.

Opções: banco público philippdubach/options-data (SPY, QQQ; diário por strike com open interest e IV, 2008 → 16/12/2025).
Preço: futuros ES=F e NQ=F do Yahoo em velas de 1 hora (o Yahoo guarda ~2 anos de 1H).

Para cada dia D com opções, calcula os níveis com a MESMA fórmula do gex.py (2 primeiros vencimentos, ±2,5% do preço,
peso = open interest (ou volume), IV (0,20 se faltar), Black-Scholes, GEX líquido por strike) e leva ao preço do futuro
pela razão futuro/ETF no fechamento de D. Os níveis valem para o dia seguinte (D+1), das 09:00 às 16:00 NY.

Mede, no 1º toque de cada nível, se o preço respeitou ou rompeu, e compara com níveis de controle
(as mesmas distâncias, sorteadas entre os dias) para ver se as zonas fazem diferença de verdade.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds
import yfinance as yf
from scipy.stats import norm

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(RAIZ, ".cache_opcoes")
SAIDA = os.path.join(RAIZ, "docs", "validacao_zonas.json")
BASE = "https://static.philippdubach.com/data/options"
NY = "America/New_York"
R = 0.042
RANGO = 0.025
DESDE = pd.Timestamp("2024-11-01")
ATIVOS = {"NQ": ("qqq", "NQ=F", "Nasdaq · NQ"), "ES": ("spy", "ES=F", "S&P 500 · ES")}
REJ = 0.003    # respeitou: preço volta 0,3% a partir do nível...
ROMPE = 0.001  # ...antes de um fechamento de 1H 0,1% além do nível (rompeu)


ESPELHO = os.environ.get("OPCOES_DIR")  # clone do espelho anahatsingh-ui/options-dataset-hist


def arquivos(tk, nome):
    """Arquivos locais do espelho (se houver) ou download do endereço original."""
    if ESPELHO:
        import glob
        if nome == "underlying":
            c = glob.glob(os.path.join(ESPELHO, tk, "underlying*.parquet"))
            return c[0]
        c = sorted(glob.glob(os.path.join(ESPELHO, tk, "options_*.parquet")))
        anos = [f for f in c if f[-12:-8].isdigit() and int(f[-12:-8]) >= DESDE.year]
        return anos or c
    return baixar(tk, nome)


def baixar(tk, nome):
    os.makedirs(CACHE, exist_ok=True)
    p = os.path.join(CACHE, f"{tk}_{nome}.parquet")
    if not os.path.exists(p):
        print("baixando", tk, nome)
        req = urllib.request.Request(f"{BASE}/{tk}/{nome}.parquet", headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=600) as r, open(p, "wb") as f:
            while True:
                b = r.read(1 << 22)
                if not b:
                    break
                f.write(b)
    return p


def gamma_bs(S, K, T, sigma):
    d1 = (np.log(S / K) + (R + 0.5 * sigma ** 2) * T) / (sigma * np.sqrt(T))
    return norm.pdf(d1) / (S * sigma * np.sqrt(T))


def niveis_do_dia(ch: pd.DataFrame, S: float, dia: pd.Timestamp):
    agora = (dia + pd.Timedelta(days=1)).tz_localize("UTC") + pd.Timedelta(hours=12, minutes=45)
    exps = sorted(e for e in ch["expiration"].unique() if pd.Timestamp(e).tz_localize("UTC") + pd.Timedelta(hours=20) >= agora)[:2]
    sub = ch[ch["expiration"].isin(exps)].copy()
    sub = sub[(sub["strike"] > S * (1 - RANGO)) & (sub["strike"] < S * (1 + RANGO))]
    oi = sub["open_interest"].fillna(0)
    vol = sub["volume"].fillna(0)
    sub["peso"] = np.where(oi > 0, oi, vol)
    iv = sub["implied_volatility"].fillna(0.20)
    sub["iv"] = np.where(iv > 0.01, iv, 0.20)
    sub = sub[sub["peso"] > 0]
    if sub.empty:
        return None
    T = ((pd.to_datetime(sub["expiration"]).dt.tz_localize("UTC") - agora).dt.total_seconds() / (365 * 86400)).clip(lower=0.5 / 365)
    sinal = np.where(sub["type"].str.lower().str.startswith("c"), 1, -1)
    g = gamma_bs(S, sub["strike"].to_numpy(), T.to_numpy(), sub["iv"].to_numpy())
    sub["gex"] = sinal * g * sub["peso"].to_numpy() * 100 * S ** 2 * 0.01
    tot = sub.groupby("strike")["gex"].sum().sort_index()
    cw = float(tot.idxmax())
    pw = float(tot.idxmin())
    gf = float(tot.cumsum().abs().idxmin())
    return cw, gf, pw


def avaliar(seg: pd.DataFrame, nivel: float, lado: int):
    """lado=+1: nível acima do preço (Call Wall). -1: abaixo (Put Wall). Retorna None se não tocou."""
    h, l, c, o = (seg[k].to_numpy() for k in ("High", "Low", "Close", "Open"))
    if lado == 1 and o[0] >= nivel or lado == -1 and o[0] <= nivel:
        return None  # abriu do outro lado: não é um 1º toque vindo de fora
    toque = None
    for i in range(len(seg)):
        if (h[i] >= nivel) if lado == 1 else (l[i] <= nivel):
            toque = i
            break
    if toque is None:
        return None
    alvo = nivel * (1 - REJ) if lado == 1 else nivel * (1 + REJ)
    rompe = nivel * (1 + ROMPE) if lado == 1 else nivel * (1 - ROMPE)
    res = "nada"
    for i in range(toque, len(seg)):
        if (c[i] > rompe) if lado == 1 else (c[i] < rompe):
            res = "rompeu"
            break
        if (l[i] <= alvo) if lado == 1 else (h[i] >= alvo):
            res = "respeitou"
            break
    depois = seg.iloc[toque:]
    contra = (nivel - depois["Low"].min()) / nivel if lado == 1 else (depois["High"].max() - nivel) / nivel
    favor = (depois["High"].max() - nivel) / nivel if lado == 1 else (nivel - depois["Low"].min()) / nivel
    return {"res": res, "hora": seg.index[toque].strftime("%H:%M"), "reacao_pct": round(100 * contra, 3), "alem_pct": round(100 * favor, 3)}


def resumo(evs):
    n = len(evs)
    if not n:
        return {"n": 0}
    r = sum(e["res"] == "respeitou" for e in evs)
    b = sum(e["res"] == "rompeu" for e in evs)
    return {"n": n, "respeitou": r, "rompeu": b, "nada": n - r - b, "pct_respeitou": round(100 * r / n, 1),
            "pct_rompeu": round(100 * b / n, 1), "reacao_media_pct": round(float(np.mean([e["reacao_pct"] for e in evs])), 3)}


def main():
    saida = {"gerado": pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds"),
             "regras": {"respeitou_pct": REJ * 100, "rompeu_pct": ROMPE * 100, "janela": "09:00-16:00 NY, velas de 1H",
                        "fonte_opcoes": "github.com/philippdubach/options-data", "fonte_preco": "Yahoo 1H"},
             "ativos": {}}
    rng = np.random.default_rng(7)
    for cod, (etf, fut, nome) in ATIVOS.items():
        und = pd.read_parquet(arquivos(etf, "underlying"))
        print(etf, "underlying cols:", list(und.columns)[:8])
        dcol = "date" if "date" in und.columns else und.columns[0]
        ccol = next(c for c in und.columns if c.lower() in ("close", "adj_close", "price"))
        und[dcol] = pd.to_datetime(und[dcol]).dt.tz_localize(None).dt.normalize()
        und = und.set_index(dcol)[ccol].astype(float)
        dset = ds.dataset(arquivos(etf, "options"), format="parquet")
        cols = ["expiration", "strike", "type", "volume", "open_interest", "date", "implied_volatility"]
        tipo = dset.schema.field("date").type
        if pa.types.is_timestamp(tipo):
            lim = pa.scalar(DESDE.to_pydatetime(), type=tipo) if tipo.tz is None else pa.scalar(DESDE.tz_localize("UTC").to_pydatetime(), type=tipo)
        elif pa.types.is_date(tipo):
            lim = pa.scalar(DESDE.date(), type=tipo)
        else:
            lim = DESDE.strftime("%Y-%m-%d")
        print(cod, "tipo da coluna date:", tipo)
        tab = dset.to_table(columns=cols, filter=ds.field("date") >= lim)
        op = tab.to_pandas()
        op["date"] = pd.to_datetime(op["date"]).dt.tz_localize(None).dt.normalize()
        op = op[op["date"] >= DESDE]
        op["expiration"] = pd.to_datetime(op["expiration"]).dt.tz_localize(None).dt.normalize()
        print(cod, "linhas de opções desde", DESDE.date(), len(op), "até", op["date"].max())

        h1 = yf.download(fut, period="730d", interval="60m", prepost=True, progress=False, auto_adjust=False)
        if isinstance(h1.columns, pd.MultiIndex):
            h1.columns = h1.columns.get_level_values(0)
        h1 = h1.dropna(subset=["Open", "High", "Low", "Close"])
        h1.index = pd.to_datetime(h1.index, utc=True).tz_convert(NY)
        dfut = h1["Close"].groupby(h1.index.date).last()

        dias = []
        for dia, ch in op.groupby("date"):
            if dia not in und.index:
                continue
            S = float(und.loc[dia])
            lv = niveis_do_dia(ch, S, dia)
            if lv is None:
                continue
            fc = dfut.get(dia.date())
            if fc is None:
                continue
            ratio = float(fc) / S
            prox = [d for d in dfut.index if d > dia.date()]
            if not prox:
                continue
            d1 = prox[0]
            seg = h1[(h1.index.date == d1) & (h1.index.hour >= 9) & (h1.index.hour < 16)]
            if len(seg) < 4:
                continue
            cw, gf, pw = (x * ratio for x in lv)
            aber = float(seg["Open"].iloc[0])
            dias.append({"dia": str(d1), "cw": round(cw, 2), "gf": round(gf, 2), "pw": round(pw, 2), "abertura": round(aber, 2),
                         "max": round(float(seg["High"].max()), 2), "min": round(float(seg["Low"].min()), 2),
                         "fech": round(float(seg["Close"].iloc[-1]), 2),
                         "cw_ev": avaliar(seg, cw, 1), "pw_ev": avaliar(seg, pw, -1), "_seg": seg})
        if not dias:
            continue
        ev_cw = [d["cw_ev"] for d in dias if d["cw_ev"]]
        ev_pw = [d["pw_ev"] for d in dias if d["pw_ev"]]
        # controle: mesmas distâncias (em %) da abertura, sorteadas entre os dias
        dist_cw = np.array([d["cw"] / d["abertura"] - 1 for d in dias])
        dist_pw = np.array([d["pw"] / d["abertura"] - 1 for d in dias])
        ctl_cw, ctl_pw = [], []
        for _ in range(200):
            pc, pp = rng.permutation(dist_cw), rng.permutation(dist_pw)
            for d, a, b in zip(dias, pc, pp):
                e = avaliar(d["_seg"], d["abertura"] * (1 + a), 1) if a > 0 else None
                if e:
                    ctl_cw.append(e)
                e = avaliar(d["_seg"], d["abertura"] * (1 + b), -1) if b < 0 else None
                if e:
                    ctl_pw.append(e)
        # regime da Gamma Flip: amplitude do dia acima × abaixo
        acima = [(d["max"] - d["min"]) / d["abertura"] * 100 for d in dias if d["abertura"] >= d["gf"]]
        abaixo = [(d["max"] - d["min"]) / d["abertura"] * 100 for d in dias if d["abertura"] < d["gf"]]
        for d in dias:
            d.pop("_seg")
        saida["ativos"][cod] = {
            "nome": nome, "de": dias[0]["dia"], "ate": dias[-1]["dia"], "dias": len(dias),
            "call_wall": resumo(ev_cw), "put_wall": resumo(ev_pw),
            "controle_call": resumo(ctl_cw), "controle_put": resumo(ctl_pw),
            "gamma_flip": {"dias_acima": len(acima), "amplitude_acima_pct": round(float(np.mean(acima)), 3) if acima else None,
                           "dias_abaixo": len(abaixo), "amplitude_abaixo_pct": round(float(np.mean(abaixo)), 3) if abaixo else None},
            "lista": dias,
        }
        a = saida["ativos"][cod]
        print(cod, a["de"], "→", a["ate"], a["dias"], "dias")
        print("  Call Wall:", a["call_wall"], "| controle:", a["controle_call"])
        print("  Put Wall: ", a["put_wall"], "| controle:", a["controle_put"])
        print("  Gamma Flip:", a["gamma_flip"])
    json.dump(saida, open(SAIDA, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"), default=str)


if __name__ == "__main__":
    main()
