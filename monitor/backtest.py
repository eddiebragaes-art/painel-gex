"""Backtest das capturas CRT + CISD para a conta virtual do painel (docs/backtest.html).

Para cada tempo (1H, 90m, 4H, 7H, D) e cada vela C2 do histórico, anda vela a vela no 5m, SEM olhar o futuro:
- captura: a C2 passou da máxima (venda) / mínima (compra) do C1 e o fechamento de 5m está de volta dentro do C1;
  depois que a C2 fecha, ela precisa ter fechado dentro do C1. A captura cai se o preço passar do extremo do C2.
- CISD: nível = FindCISDLevel no extremo do C2 até aquele momento; o 1º fechamento de 5m além dele é a ENTRADA.
- stop = extremo do C2 no momento da entrada; alvo de referência = extremo oposto do C1.
- a operação vai até o stop ou até o fim do dia de negociação (17:00 NY). Mesmo candle com stop e alvo = stop.
Guarda, por entrada, o quanto andou a favor antes do stop (em R), para a página testar alvos diferentes.
Variante OTE (campo "ote" de cada entrada): ordem limitada na retração de 70,5% (faixa 62-79%) da perna
extremo do C2 → ponto mais longe até o CISD, mesmo stop. Serve para comparar "entrar no CISD" x "esperar a OTE".
Também marca, na hora da entrada, quais outros tempos tinham captura no mesmo sentido (confluências).

Os dados de 5m são guardados em monitor/dados/ a cada execução, então o histórico cresce além dos 60 dias do Yahoo.
"""
from __future__ import annotations

import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import motor as M  # noqa: E402

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(RAIZ, "monitor", "config.json"), encoding="utf-8"))
DADOS = os.path.join(RAIZ, "monitor", "dados")
SAIDA = os.path.join(RAIZ, "docs", "backtest.json")
GEXH = os.path.join(RAIZ, "monitor", "gex_hist.json")
SEC = {"15m": 900, "30m": 1800, "1H": 3600, "90m": 5400, "2H": 7200, "3H": 10800, "4H": 14400, "7H": 25200, "D": 86400}
SESS = CFG["sessoes_4h_ny"]
OTE_FAIXA = (0.62, 0.79)  # Optimal Trade Entry: retração de 62% a 79% da perna
OTE_ENTRADA = 0.705       # ordem limitada no meio da faixa


def all_htf(df: pd.DataFrame, sec: int, ciclo: int = 18) -> list[M.HBar]:
    return M.build_htf(df, sec, n=10 ** 9, cyc_h=ciclo)[::-1]  # mais velha primeiro


def dia_negociacao(ts: pd.Timestamp, ciclo: int = 18) -> str:
    """Dia de negociação: começa no ciclo do ativo (18h futuros, 17h Forex/DXY)."""
    t = ts.tz_convert(M.NY)
    return (t + pd.Timedelta(hours=24 - ciclo)).strftime("%Y-%m-%d")


def sessao_4h(ts: pd.Timestamp, ciclo: int = 18) -> str:
    t = ts.tz_convert(M.NY)
    m = (t.hour * 60 + t.minute - ciclo * 60) % 1440
    h = (ciclo + 4 * (m // 240)) % 24
    tabela = CFG["sessoes_4h_forex_ny"] if ciclo == 17 else SESS
    return tabela.get(f"{h:02d}:00", f"{h:02d}:00")


def fim_do_dia(ts: pd.Timestamp) -> pd.Timestamp:
    t = ts.tz_convert(M.NY)
    fim = t.normalize() + pd.Timedelta(hours=17)
    if t >= fim:
        fim += pd.Timedelta(days=1)
    return fim.tz_convert("UTC")


def scan(df: pd.DataFrame, tf: str, ciclo: int = 18):
    """Entradas (CISD) de um tempo + matriz de capturas ativas (para confluência)."""
    sec = SEC[tf]
    o, h, l, c = (df[k].to_numpy() for k in ("Open", "High", "Low", "Close"))
    idx = df.index
    n = len(df)
    ativo = {1: np.zeros(n, bool), -1: np.zeros(n, bool)}
    trades = []
    bars = all_htf(df, sec, ciclo)
    cache: dict = {}
    for k in range(1, len(bars)):
        c1, c2 = bars[k - 1], bars[k]
        lim = bars[min(k + 3, len(bars) - 1)].ci if k + 3 < len(bars) else n - 1
        for d in (-1, 1):
            venda = d == -1
            nivel_c1 = c1.h if venda else c1.l
            alvo = c1.l if venda else c1.h
            ext, ext_i = None, None
            ini, fim = None, None
            entrou = False
            livre_em = -1  # depois de um stop, uma nova entrada (novo extremo + novo CISD) é permitida
            for j in range(c2.oi, lim + 1):
                dentro_c2 = j <= c2.ci
                if dentro_c2:
                    v = h[j] if venda else l[j]
                    if ext is None or (v > ext if venda else v < ext):
                        ext, ext_i = v, j
                else:
                    if j == c2.ci + 1 and not ((c2.c < c1.h) if venda else (c2.c > c1.l)):
                        break  # C2 fechou fora do C1: não é captura
                    if (h[j] > ext) if venda else (l[j] < ext):
                        fim = j
                        break  # passou do extremo do C2
                if not ((ext > nivel_c1) if venda else (ext < nivel_c1)):
                    continue
                valida = (c[j] < c1.h) if venda else (c[j] > c1.l)
                if dentro_c2 and not valida:
                    continue
                if ini is None:
                    ini = j
                if (l[j] <= alvo) if venda else (h[j] >= alvo):
                    fim = j
                    break  # alvo do C1 alcançado: captura encerrada
                if entrou and (livre_em < 0 or j <= livre_em):
                    continue
                key = (ext_i, d)
                if key not in cache:
                    cache[key] = M.find_cisd_level(o, c, ext_i, 1 if venda else -1)[0]
                lvl = cache[key]
                if not np.isfinite(lvl):
                    continue
                if (c[j] < lvl and c[j] < c1.h) if venda else (c[j] > lvl and c[j] > c1.l):
                    entrou = True
                    ent, stop = float(c[j]), float(ext)
                    risco = (stop - ent) if venda else (ent - stop)
                    if risco <= 0 or ((ent <= alvo) if venda else (ent >= alvo)):
                        continue
                    tr = resultado(df, j, d, ent, stop, float(alvo), risco, tf, c1, c2, float(lvl), ciclo)
                    tr["ote"] = ote(df, ext_i, j, d, stop, float(alvo), tf, c1, c2, float(lvl), ciclo=ciclo)
                    livre_em = tr.pop("_k") if tr["stopou"] and not tr["alvo_ok"] else -1
                    if livre_em >= 0:
                        cache.clear()
                    trades.append(tr)
            if ini is not None:
                ativo[d][ini:(fim if fim is not None else lim) + 1] = True
    return trades, ativo


def resultado(df, j, d, ent, stop, alvo, risco, tf, c1, c2, lvl, ciclo=18):
    h, l, c = (df[k].to_numpy() for k in ("High", "Low", "Close"))
    idx = df.index
    venda = d == -1
    fim_t = fim_do_dia(idx[j])
    mfe, stopou, alvo_ok, saida_r, saida_t = 0.0, False, False, None, None
    alvo_r = ((ent - alvo) if venda else (alvo - ent)) / risco
    k = j + 1
    while k < len(df) and idx[k] < fim_t:
        bate_stop = (h[k] >= stop) if venda else (l[k] <= stop)
        if bate_stop:
            stopou, saida_r, saida_t = True, -1.0, idx[k]
            break
        fav = ((ent - l[k]) if venda else (h[k] - ent)) / risco
        mfe = max(mfe, fav)
        if not alvo_ok and fav >= alvo_r:
            alvo_ok = True
        k += 1
    if saida_r is None:
        k = min(k, len(df)) - 1
        if idx[k] + pd.Timedelta(minutes=5) < fim_t and k == len(df) - 1:
            aberta = True
        else:
            aberta = False
        saida_r = ((ent - c[k]) if venda else (c[k] - ent)) / risco
        saida_t = idx[k]
    else:
        aberta = False
    return {
        "tf": tf, "lado": "venda" if venda else "compra",
        "dia": dia_negociacao(idx[j], ciclo), "t": M.hora(idx[j]), "hora": M.hora(idx[j])[-5:],
        "ses": sessao_4h(idx[j], ciclo), "c2": M.hora(c2.t), "c2_ses": sessao_4h(c2.t, ciclo),
        "ent": round(ent, 2), "stop": round(stop, 2), "alvo": round(alvo, 2), "cisd": round(lvl, 2),
        "risco": round(risco, 2), "alvo_r": round(alvo_r, 2), "mfe": round(mfe, 2),
        "stopou": stopou, "alvo_ok": alvo_ok, "fim_r": round(saida_r, 2), "saida": M.hora(saida_t),
        "aberta": aberta, "_j": j, "_k": k,
    }


def ote(df, ext_i, j, d, stop, alvo, tf, c1, c2, lvl, nivel=OTE_ENTRADA, ciclo=18):
    """Variante OTE da mesma entrada: em vez de entrar no fechamento do CISD, deixa uma ordem limitada
    na retração 'nivel' (padrão 70,5%) da perna que vai do extremo do C2 até o ponto mais longe alcançado
    até a vela do CISD. Stop igual (extremo do C2). A ordem é cancelada se o preço chegar ao alvo do C1,
    passar do stop ou o dia acabar (17:00 NY) antes de preencher. Vela que toca a ordem e o stop = stop."""
    h, l = df["High"].to_numpy(), df["Low"].to_numpy()
    idx = df.index
    venda = d == -1
    topo = float(l[ext_i:j + 1].min() if venda else h[ext_i:j + 1].max())  # fim da perna
    perna = (stop - topo) if venda else (topo - stop)
    if perna <= 0:
        return None
    preco = (topo + nivel * perna) if venda else (topo - nivel * perna)
    zona = sorted([(topo + f * perna) if venda else (topo - f * perna) for f in OTE_FAIXA])
    fim_t = fim_do_dia(idx[j])
    k = j + 1
    while k < len(df) and idx[k] < fim_t:
        if (l[k] <= alvo) if venda else (h[k] >= alvo):
            break  # foi ao alvo sem voltar: perdeu a entrada
        if (h[k] >= preco) if venda else (l[k] <= preco):
            risco = (stop - preco) if venda else (preco - stop)
            tr = resultado(df, k, d, preco, stop, alvo, risco, tf, c1, c2, lvl)
            # mesma vela tocou a ordem e o stop: conta como stop
            if (h[k] >= stop) if venda else (l[k] <= stop):
                tr.update(stopou=True, alvo_ok=False, fim_r=-1.0, mfe=0.0, saida=M.hora(idx[k]))
            return {"ent": round(preco, 2), "t": tr["t"], "risco": round(risco, 2), "alvo_r": tr["alvo_r"],
                    "mfe": tr["mfe"], "stopou": tr["stopou"], "alvo_ok": tr["alvo_ok"], "fim_r": tr["fim_r"],
                    "saida": tr["saida"], "aberta": tr["aberta"], "zona": [round(z, 2) for z in zona]}
        if (h[k] >= stop) if venda else (l[k] <= stop):
            break
        k += 1
    return {"ent": round(preco, 2), "t": None, "zona": [round(z, 2) for z in zona]}


def gex_flag(df, tr, gh, cod):
    """Toque na Call Wall (venda) / Put Wall (compra) entre 08:45 NY e a entrada, se houver níveis guardados do dia."""
    dia = gh.get(cod, {}).get(tr["dia"])
    if not dia:
        return None
    nivel = dia.get("cw" if tr["lado"] == "venda" else "pw")
    if nivel is None:
        return None
    t = pd.Timestamp(tr["t"], tz=M.NY)
    desde = t.normalize() + pd.Timedelta(hours=8, minutes=45)
    if t < desde:
        return False
    sub = df[(df.index >= desde.tz_convert("UTC")) & (df.index <= t.tz_convert("UTC"))]
    zw = nivel * CFG["zona_gex_pct"] / 100
    return bool(((sub["High"] >= nivel - zw) & (sub["Low"] <= nivel + zw)).any())


def guardar_dados(cod: str, novo: pd.DataFrame) -> pd.DataFrame:
    os.makedirs(DADOS, exist_ok=True)
    p = os.path.join(DADOS, f"{cod}_5m.csv.gz")
    if os.path.exists(p):
        velho = pd.read_csv(p, index_col=0)
        velho.index = pd.to_datetime(velho.index, utc=True)
        novo = pd.concat([velho, novo])
        novo = novo[~novo.index.duplicated(keep="last")].sort_index()
    novo.round(4).to_csv(p, compression="gzip")
    return novo


def main(dados_prontos: dict | None = None):
    ativos = CFG["ativos"]
    if dados_prontos is None:
        import yfinance as yf
        raw = yf.download([a["yahoo"] for a in ativos.values()], period="59d", interval="5m", group_by="ticker",
                          prepost=True, auto_adjust=False, progress=False, threads=False)
    gh = json.load(open(GEXH, encoding="utf-8")) if os.path.exists(GEXH) else {}
    saida = {"gerado": pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds"), "tfs": CFG["mapas"],
             "sessoes": list(SESS.values()), "ativos": {}, "trades": []}
    for cod, a in ativos.items():
        if dados_prontos is not None:
            df = dados_prontos[cod]
        else:
            try:
                df = raw[a["yahoo"]][["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Open", "High", "Low", "Close"])
            except KeyError:
                df = pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"], index=pd.DatetimeIndex([], tz="UTC"))
            df.index = pd.to_datetime(df.index, utc=True)
            agora = pd.Timestamp.now(tz="UTC")
            df = df[df.index + pd.Timedelta(minutes=5) <= agora]
            df = guardar_dados(cod, df)
            if len(df) < 500:
                print(cod, "sem dados suficientes")
                continue
        todas, mat = [], {}
        for tf in CFG["mapas"]:
            tr, at = scan(df, tf, int(a.get("ciclo_ny", 18)))
            todas += tr
            mat[tf] = at
        for tr in todas:
            j = tr.pop("_j")
            tr.pop("_k", None)
            d = -1 if tr["lado"] == "venda" else 1
            tr["conf"] = {tf: bool(mat[tf][d][j]) for tf in CFG["mapas"] if tf != tr["tf"]}
            tr["gex"] = gex_flag(df, tr, gh, cod)
            tr["ativo"] = cod
        saida["ativos"][cod] = {"nome": a["nome"], "de": M.hora(df.index[0]), "ate": M.hora(df.index[-1]),
                                "pt": a.get("valor_ponto", {})}
        saida["trades"] += todas
        n = len(todas)
        ok = sum(t["alvo_ok"] for t in todas)
        print(f"{cod}: {len(df)} velas 5m, {n} entradas CISD, {ok} chegaram ao alvo do C1 antes do stop")
    saida["trades"].sort(key=lambda t: t["t"])
    json.dump(saida, open(SAIDA, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    main()
