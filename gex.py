"""Calcula os níveis GEX (Call Wall, Gamma Flip, Put Wall) dos 9 ativos
e grava docs/data.json + docs/history.json para o painel web.
Mesma lógica do niveles_tv.py do Eddie."""
import json
import os
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf
from scipy.stats import norm

ACTIVOS = {
    "US500":   ("SPY", "^GSPC"),
    "NAS100":  ("QQQ", "NQ=F"),
    "US30":    ("DIA", "^DJI"),
    "US2000":  ("IWM", "^RUT"),
    "XAUUSD":  ("GLD", "GC=F"),
    "XAGUSD":  ("SLV", "SI=F"),
    "WTI":     ("USO", "CL=F"),
    "BTCUSDT": ("IBIT", "BTC-USD"),
    "ETHUSDT": ("ETHA", "ETH-USD"),
}
VOLATEIS = ["BTCUSDT", "ETHUSDT", "WTI", "XAGUSD"]
R = 0.042
PASTA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs")
HIST_HORAS = 72  # quanto histórico guardar
NY = ZoneInfo("America/New_York")
HORA_FIXA = (8, 45)  # níveis do dia: fixados às 8:45 de Nova York (instrução da equipe)


def griegas_bs(S, K, T, r, sigma):
    if T <= 0 or sigma <= 0:
        return 0.0, 0.0, 0.0
    sqrtT = np.sqrt(T)
    d1 = (np.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * sqrtT)
    d2 = d1 - sigma * sqrtT
    pdf_d1 = norm.pdf(d1)
    gamma = pdf_d1 / (S * sigma * sqrtT)
    vanna = -pdf_d1 * (d2 / sigma)
    charm = -pdf_d1 * ((2 * r * T - d2 * sigma * sqrtT) / (2 * T * sigma * sqrtT))
    return gamma, vanna, charm


def historico(tk, interval):
    """Últimos dias de velas do Yahoo. Em 30/12/2026 o Yahoo passou a devolver
    vazio para os futuros (NQ=F, GC=F, SI=F, CL=F) quando se pede period="5d",
    mas continuou respondendo com data de início. Se vier vazio, pede assim."""
    h = tk.history(period="5d", interval=interval)
    if h.empty or h["Close"].dropna().empty:
        inicio = (datetime.now(NY) - timedelta(days=7)).date().isoformat()
        h = tk.history(start=inicio, interval=interval)
        print(f"{tk.ticker} {interval}: vazio com period=5d; com start={inicio} vieram {len(h)} velas")
    return h


def ultimo_preco(tk):
    h = historico(tk, "1d")["Close"].dropna()
    return float(h.iloc[-1])


def ratio_alinhado(etf, ref, S, precio_ref):
    """Relação ETF -> ativo de referência medida NO MESMO HORÁRIO.
    Cripto e futuros andam 24h, mas o ETF só negocia no horário de NY.
    Comparar o fechamento do ETF com o preço de agora do BTC/ETH/ouro faria
    os níveis "andarem" junto com o preço de madrugada. Aqui usamos o preço
    da referência no horário da última vela do ETF."""
    try:
        he = historico(etf, "15m")["Close"].dropna()
        hr = historico(ref, "15m")["Close"].dropna()
        t = he.index[-1]
        hr = hr[hr.index <= t]
        if len(hr) and (t - hr.index[-1]).total_seconds() <= 3600:
            return float(hr.iloc[-1]) / float(he.iloc[-1])
    except Exception as e:
        print("ratio alinhado falhou, usando o simples:", e)
    return precio_ref / S


def procesar(nombre, etf_tk, ref_tk):
    etf = yf.Ticker(etf_tk)
    ref = yf.Ticker(ref_tk)
    S = ultimo_preco(etf)
    precio_ref = ultimo_preco(ref)
    # Conversão IGUAL ao script original da equipe: último close da referência / último close do ETF
    ratio = precio_ref / S
    ratio_sync = ratio_alinhado(etf, ref, S, precio_ref)  # alternativa (só referência, em Detalhes)

    ahora = datetime.now(timezone.utc)
    datos = []
    oi_total = 0.0
    rango = 0.05 if nombre in VOLATEIS else 0.025
    vencs = list(etf.options[:2])

    for exp_str in vencs:
        exp_dt = datetime.strptime(exp_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        T = max((exp_dt - ahora).total_seconds() / (365.0 * 86400.0), 0.5 / 365.0)
        opt = etf.option_chain(exp_str)
        for signo, df in [(1, opt.calls), (-1, opt.puts)]:
            df = df.copy()
            oi = pd.to_numeric(df["openInterest"], errors="coerce").fillna(0)
            vol = pd.to_numeric(df["volume"], errors="coerce").fillna(0)
            iv_col = pd.to_numeric(df["impliedVolatility"], errors="coerce").fillna(0.20)
            df["peso"] = np.where(oi > 0, oi, vol)
            df["iv"] = np.where(iv_col > 0.01, iv_col, 0.20)
            df = df[(df["strike"] > S * (1 - rango)) & (df["strike"] < S * (1 + rango)) & (df["peso"] > 0)]
            oi_total += float(oi[df.index].sum())
            for _, row in df.iterrows():
                K, w, iv = row["strike"], row["peso"], row["iv"]
                g, van, chm = griegas_bs(S, K, T, R, iv)
                datos.append({
                    "strike": K, "tipo": signo,
                    "gex": signo * g * w * 100 * (S ** 2) * 0.01,
                    "vanna": signo * van * w * 100 * S * 0.01,
                    "charm": signo * chm * w * 100 * (1.0 / 365.0),
                })

    df_all = pd.DataFrame(datos)
    # método alternativo: Call Wall só com calls, Put Wall só com puts
    calls_k = df_all[df_all["tipo"] == 1].groupby("strike")["gex"].sum()
    puts_k = df_all[df_all["tipo"] == -1].groupby("strike")["gex"].sum()
    cw_sep = float(calls_k.idxmax()) * ratio
    pw_sep = float(puts_k.idxmin()) * ratio
    tot = df_all.drop(columns=["tipo"]).groupby("strike").sum().reset_index()
    cw = float(tot.loc[tot["gex"].idxmax(), "strike"]) * ratio
    pw = float(tot.loc[tot["gex"].idxmin(), "strike"]) * ratio
    tot["cum"] = tot["gex"].cumsum()
    gf = float(tot.loc[tot["cum"].abs().idxmin(), "strike"]) * ratio
    vanna = "+" if tot["vanna"].sum() >= 0 else "-"
    charm = "+" if tot["charm"].sum() >= 0 else "-"

    # perfil de GEX por strike (na escala do ativo de referência) para o gráfico
    perfil = [[round(float(k) * ratio, 2), round(float(g) / 1e6, 3)]
              for k, g in zip(tot["strike"], tot["gex"])]

    return {
        "nome": nombre, "etf": etf_tk, "ref": ref_tk,
        "preco": round(precio_ref, 2), "preco_etf": round(S, 2),
        "cw": round(cw, 2), "gf": round(gf, 2), "pw": round(pw, 2),
        "vanna": vanna, "charm": charm,
        "gex_total_mi": round(float(tot["gex"].sum()) / 1e6, 2),
        "vencimentos": vencs,
        "volatil": nombre in VOLATEIS,
        "alt": {"cw": round(cw_sep, 2), "pw": round(pw_sep, 2)},
        "sync": {"cw": round(cw / ratio * ratio_sync, 2), "gf": round(gf / ratio * ratio_sync, 2), "pw": round(pw / ratio * ratio_sync, 2)},
        "perfil": perfil,
        # R: preço da referência (mesmo contrato dos níveis) no momento do cálculo, para o basis automático do indicador
        "tv": f"{nombre}|{cw:.2f}|{gf:.2f}|{pw:.2f}|V:{vanna} C:{charm}|R:{precio_ref:.2f}@{datetime.now(NY):%H:%M}",
        "oi_total": int(oi_total),
    }


def velas(ref_tk, n=96):
    """Velas de 15 min do ativo de referência (as mais recentes)."""
    h = historico(yf.Ticker(ref_tk), "15m").dropna()
    h = h.tail(n)
    return [[int(ts.timestamp()), round(float(r.Open), 2), round(float(r.High), 2),
             round(float(r.Low), 2), round(float(r.Close), 2)] for ts, r in h.iterrows()]


def ler_json(caminho, padrao):
    try:
        with open(caminho, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return padrao


def main():
    os.makedirs(PASTA, exist_ok=True)
    agora = datetime.now(timezone.utc)
    anterior = {a["nome"]: a for a in ler_json(os.path.join(PASTA, "data.json"), {}).get("ativos", [])}
    ativos, erros = [], []
    for nombre, (etf_tk, ref_tk) in ACTIVOS.items():
        try:
            r = procesar(nombre, etf_tk, ref_tk)
            r["ok"] = True
            r["atualizado"] = agora.isoformat(timespec="seconds")
            print("OK ->", r["tv"], "preço", r["preco"])
        except Exception as e:  # mantém o último valor bom
            print("Erro em ->", nombre, e)
            erros.append(nombre)
            r = anterior.get(nombre, {"nome": nombre, "etf": etf_tk, "ref": ref_tk})
            r["ok"] = False
            r["erro"] = str(e)[:200]
        ativos.append(r)

    todas_velas = ler_json(os.path.join(PASTA, "candles.json"), {})
    for nombre, (etf_tk, ref_tk) in ACTIVOS.items():
        try:
            todas_velas[nombre] = velas(ref_tk)
        except Exception as e:
            print("Velas falharam ->", nombre, e)
    with open(os.path.join(PASTA, "candles.json"), "w", encoding="utf-8") as f:
        json.dump(todas_velas, f, separators=(",", ":"))

    # ---- níveis do dia, fixados às 8:45 NY ----
    agora_ny = agora.astimezone(NY)
    hoje = agora_ny.date().isoformat()
    caminho_fixo = os.path.join(PASTA, "niveis_dia.json")
    fixo = ler_json(caminho_fixo, {})
    forcar = os.environ.get("FIXAR_AGORA") == "1"
    hora_ok = (agora_ny.hour, agora_ny.minute) >= HORA_FIXA
    if forcar or (agora_ny.weekday() < 5 and hora_ok and fixo.get("data") != hoje):
        anterior_fixo = fixo.get("niveis", {})
        niveis = {}
        for a in ativos:
            if a.get("ok"):
                oi_antes = anterior_fixo.get(a["nome"], {}).get("oi_total")
                niveis[a["nome"]] = {k: a.get(k) for k in ("cw", "gf", "pw", "vanna", "charm", "tv", "alt", "sync", "oi_total", "preco")}
                niveis[a["nome"]]["oi_mudou"] = None if oi_antes is None else (oi_antes != a.get("oi_total"))
            elif a["nome"] in anterior_fixo:
                niveis[a["nome"]] = anterior_fixo[a["nome"]]
        fixo = {"data": hoje, "gerado": agora.isoformat(timespec="seconds"),
                "hora_ny": agora_ny.strftime("%H:%M"), "niveis": niveis,
                "cadeia_tv": ";".join(n["tv"] for n in niveis.values() if n.get("tv"))}
        with open(caminho_fixo, "w", encoding="utf-8") as f:
            json.dump(fixo, f, ensure_ascii=False, separators=(",", ":"))
        print(f"NÍVEIS DO DIA FIXADOS ({hoje} {fixo['hora_ny']} NY)")
        for nome, n in niveis.items():
            print("  ", n.get("tv"), "| OI mudou desde ontem:", n.get("oi_mudou"))

    # garante o campo R: (preço da referência no horário do cálculo) nas linhas fixas antigas
    if fixo.get("niveis"):
        mudou = False
        for n in fixo["niveis"].values():
            if n.get("tv") and "|R:" not in n["tv"] and n.get("preco") and not n.get("manual"):
                n["tv"] += f"|R:{float(n['preco']):.2f}@{fixo.get('hora_ny', '08:45')}"
                mudou = True
        if mudou:
            fixo["cadeia_tv"] = ";".join(n["tv"] for n in fixo["niveis"].values() if n.get("tv"))
            with open(caminho_fixo, "w", encoding="utf-8") as f:
                json.dump(fixo, f, ensure_ascii=False, separators=(",", ":"))

    # o painel mostra os níveis fixos; os calculados agora ficam como "ao vivo"
    for a in ativos:
        n = fixo.get("niveis", {}).get(a["nome"])
        if n and a.get("cw") is not None:
            a["ao_vivo"] = {"cw": a["cw"], "gf": a["gf"], "pw": a["pw"], "alt": a.get("alt")}
            for k in ("cw", "gf", "pw", "vanna", "charm", "tv", "alt", "sync"):
                if n.get(k) is not None:
                    a[k] = n[k]

    validos = [a["tv"] for a in ativos if a.get("tv")]
    data = {
        "gerado": agora.isoformat(timespec="seconds"),
        "erros": erros,
        "cadeia_tv": fixo.get("cadeia_tv") or ";".join(validos),
        "fixo": {"data": fixo.get("data"), "gerado": fixo.get("gerado"), "hora_ny": fixo.get("hora_ny"), "hoje": fixo.get("data") == hoje, "manual": fixo.get("manual", False)} if fixo else None,
        "ativos": ativos,
    }
    with open(os.path.join(PASTA, "data.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))

    hist = ler_json(os.path.join(PASTA, "history.json"), {})
    limite = agora - timedelta(hours=HIST_HORAS)
    ts = agora.isoformat(timespec="seconds")
    for a in ativos:
        if not a.get("ok"):
            continue
        serie = hist.get(a["nome"], [])
        serie = [p for p in serie if datetime.fromisoformat(p[0]) >= limite]
        serie.append([ts, a["preco"], a["cw"], a["gf"], a["pw"]])
        hist[a["nome"]] = serie
    with open(os.path.join(PASTA, "history.json"), "w", encoding="utf-8") as f:
        json.dump(hist, f, separators=(",", ":"))

    if len(erros) == len(ACTIVOS):
        raise SystemExit("Nenhum ativo calculado")


if __name__ == "__main__":
    main()
