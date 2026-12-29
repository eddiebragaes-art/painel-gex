"""Roda o checklist GEX + CRT + Zona Key e grava docs/checklist.json para a página docs/checklist.html.

Fonte de dados do protótipo: Yahoo Finance (futuros NQ=F, ES=F, GC=F), velas de 5 minutos.
O Yahoo entrega os futuros da CME com uns 10 minutos de atraso.
Alerta no Telegram é opcional: defina TELEGRAM_TOKEN e TELEGRAM_CHAT nos segredos do repositório.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import pandas as pd
import yfinance as yf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import motor as M  # noqa: E402
from json_seguro import dump_seguro  # noqa: E402
import narrativa as N  # noqa: E402

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(RAIZ, "monitor", "config.json"), encoding="utf-8"))
SAIDA = os.path.join(RAIZ, "docs", "checklist.json")
ENVIADOS = os.path.join(RAIZ, "monitor", "enviados.json")
GEXH = os.path.join(RAIZ, "monitor", "gex_hist.json")
NIVEIS = os.path.join(RAIZ, "docs", "niveis_dia.json")
SEC = {"15m": 900, "30m": 1800, "1H": 3600, "90m": 5400, "2H": 7200, "3H": 10800, "4H": 14400, "7H": 25200, "D": 86400}


def baixar(tickers: list[str], tf_min: int) -> dict[str, pd.DataFrame]:
    raw = yf.download(tickers, period="8d", interval=f"{tf_min}m", group_by="ticker", prepost=True,
                      auto_adjust=False, progress=False, threads=True)
    agora = pd.Timestamp.now(tz="UTC")
    out = {}
    for tk in tickers:
        try:
            df = raw[tk][["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Open", "High", "Low", "Close"])
        except KeyError:
            continue
        if df.index.tz is None:
            df.index = df.index.tz_localize("UTC")
        # só velas fechadas
        df = df[df.index + pd.Timedelta(minutes=tf_min) <= agora]
        out[tk] = df
    # o yfinance às vezes falha um ticker com "database is locked" quando baixa em paralelo: tenta de novo, um por vez
    for tk in [t for t in tickers if t not in out or out[t].empty]:
        try:
            r = yf.download(tk, period="8d", interval=f"{tf_min}m", prepost=True, auto_adjust=False,
                            progress=False, threads=False, multi_level_index=False)
            df = r[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Open", "High", "Low", "Close"])
            if df.index.tz is None:
                df.index = df.index.tz_localize("UTC")
            df = df[df.index + pd.Timedelta(minutes=tf_min) <= agora]
            if len(df):
                out[tk] = df
                print("baixado de novo:", tk)
        except Exception as e:  # noqa: BLE001
            print("falhou de novo:", tk, e)
    return out


def base_gex(dados, cfg_at, tf_min) -> float:
    """Diferença futuro - índice (ex.: ES=F - ^GSPC) na última vela em comum, para levar os níveis ao preço do futuro."""
    b = cfg_at.get("base_gex")
    if not b or b not in dados or cfg_at["yahoo"] not in dados:
        return 0.0
    f, i = dados[cfg_at["yahoo"]]["Close"], dados[b]["Close"]
    comum = f.index.intersection(i.index)
    if len(comum) == 0:
        return 0.0
    t = comum[-1]
    return float(f.loc[t] - i.loc[t])


def item(chave, ok, txt, extra=False):
    return {"chave": chave, "ok": bool(ok), "txt": txt, "extra": extra}


def sessao(hhmm: str, ciclo: int = 18) -> str:
    tabela = CFG["sessoes_4h_forex_ny"] if ciclo == 17 else CFG["sessoes_4h_ny"]
    return tabela.get(hhmm, hhmm)


def checklist_lado(lado, df, cap, alinh, zonas, nivel, toques, par_nome, ciclo=18, casas=2, tem_gex=True):
    venda = lado == "venda"
    wall = "Call Wall" if venda else "Put Wall"
    d = -1 if venda else 1
    principal = CFG["mapa_principal"]
    ok_cap = cap is not None and cap.lado == lado
    its = []
    # 1 · captura da vela 4H (C2) sobre a anterior (C1)
    if ok_cap:
        h2 = cap.c2_t[-5:]
        h1 = (pd.Timestamp(cap.c2_t) - pd.Timedelta(hours=4)).strftime("%H:%M")
        tipo = "máxima" if venda else "mínima"
        entrada = " ★" if h2 in (CFG["entradas_4h_forex_ny"] if ciclo == 17 else CFG["entradas_4h_ny"]) else ""
        its.append(item("captura", True, f"{principal} {sessao(h2, ciclo)} ({h2}){entrada} capturou a {tipo} da vela {sessao(h1, ciclo)} ({h1}): {cap.varrido:.{casas}f}"))
    else:
        its.append(item("captura", False, f"{principal}: nenhuma vela capturou a {'máxima' if venda else 'mínima'} da anterior"))
    # 2 · CISD no tempo gráfico
    tfm = CFG["tf_grafico_min"]
    if ok_cap and cap.cisd_t:
        its.append(item("cisd", True, f"CISD {tfm}m às {cap.cisd_t[-5:]} (nível {cap.cisd_nivel:.{casas}f})"))
    elif ok_cap and cap.cisd_nivel is not None:
        its.append(item("cisd", False, f"Aguarda CISD {tfm}m: fechar {'abaixo' if venda else 'acima'} de {cap.cisd_nivel:.{casas}f}"))
    else:
        its.append(item("cisd", False, f"CISD {tfm}m: aguarda captura"))
    # 3 · alinhamento com 7H / diário
    alin = [tf for tf, c in alinh.items() if c is not None and c.lado == lado and not c.alvo_ok]
    its.append(item("alinhamento", bool(alin), ("Alinhado com " + " e ".join(alin)) if alin else
                    "Sem captura de " + lado + " no " + " / ".join(alinh.keys())))
    # 4 · GEX (só ativos com níveis GEX; EURUSD/GBPUSD/DXY não têm)
    if not tem_gex:
        pass
    elif nivel is None:
        its.append(item("gex", False, f"{wall}: sem nível do dia"))
    elif not toques:
        its.append(item("gex", False, f"{wall} {nivel:.{casas}f}: ainda não tocou hoje"))
    else:
        n = len(toques)
        its.append(item("gex", n == 1, f"{wall} {nivel:.{casas}f}: 1º toque {toques[0][-5:]}" + ("" if n == 1 else f" · já tocou {n} vezes")))
    # 5 · Zona Key
    vivas = [z for z in zonas if z.live and z.dir == d]
    dentro = [z for z in vivas if z.inZ]
    if dentro:
        z = dentro[-1]
        its.append(item("zona", True, f"Preço na Zona Key 🔑 {z.bL:.{casas}f}–{z.bH:.{casas}f}"))
    elif vivas:
        z = vivas[-1]
        its.append(item("zona", False, f"Zona Key 🔑 {z.bL:.{casas}f}–{z.bH:.{casas}f} viva, preço fora"))
    else:
        its.append(item("zona", False, "Sem Zona Key de " + lado + " viva"))
    if ok_cap:
        its.append(item("smt", cap.smt, f"SMT com {par_nome}" if cap.smt else f"Sem SMT com {par_nome}", extra=True))
    if ok_cap and cap.cisd_t and cap.ote:  # informativo: no backtest a OTE não melhorou o resultado (tools/comparar_ote.py)
        lo, hi = min(cap.ote[0], cap.ote[2]), max(cap.ote[0], cap.ote[2])
        its.append(item("ote", cap.ote_tocou, f"OTE 62-79%: {lo:.{casas}f} a {hi:.{casas}f} (70,5% = {cap.ote[1]:.{casas}f})"
                        + (" · já voltou à zona" if cap.ote_tocou else " · aguardando volta"), extra=True))
    nucleo = [i for i in its if not i["extra"]]
    pontos = sum(i["ok"] for i in nucleo)
    alvo = ok_cap and cap.alvo_ok
    base_ok = ok_cap and its[1]["ok"]  # captura + CISD = o modelo de entrada
    estado = "alvo" if alvo else "pronto" if pontos == len(nucleo) else "armando" if base_ok else "aguardando"
    return {
        "lado": lado, "pontos": pontos, "total": len(nucleo), "estado": estado, "itens": its,
        "alvo": None if not ok_cap else round(cap.alvo, casas), "alvo_ok": bool(alvo),
        "c2": None if not ok_cap else cap.c2_t,
    }


def telegram(txt):
    tok, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT")
    if not tok or not chat:
        return False
    data = urllib.parse.urlencode({"chat_id": chat, "text": txt, "parse_mode": "HTML"}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data=data, timeout=15)
        return True
    except Exception as e:  # noqa: BLE001
        print("telegram falhou:", e)
        return False


def main():
    tf = CFG["tf_grafico_min"]
    ativos = CFG["ativos"]
    tickers = sorted({a["yahoo"] for a in ativos.values()} | {a["par"] for a in ativos.values()}
                     | {a["base_gex"] for a in ativos.values() if a.get("base_gex")})
    dados = baixar(tickers, tf)
    niv = json.load(open(NIVEIS, encoding="utf-8")) if os.path.exists(NIVEIS) else {}
    data_niv = niv.get("data")
    enviados = json.load(open(ENVIADOS, encoding="utf-8")) if os.path.exists(ENVIADOS) else []
    gh = json.load(open(GEXH, encoding="utf-8")) if os.path.exists(GEXH) else {}

    saida = {"gerado": datetime.now(timezone.utc).isoformat(timespec="seconds"), "fonte": "Yahoo Finance (atraso ~10 min)",
             "tf": f"{tf}m", "mapa_principal": CFG["mapa_principal"], "niveis_data": data_niv, "ativos": []}
    for cod, a in ativos.items():
        df = dados.get(a["yahoo"])
        if df is None or len(df) < 100:
            saida["ativos"].append({"cod": cod, "nome": a["nome"], "erro": "sem dados"})
            continue
        par = dados.get(a["par"])
        if par is not None and a.get("par_inverso"):
            # SMT do DXY contra EURUSD: inverte o par para comparar extremos no mesmo sentido
            par = par.copy()
            par[["High", "Low"]] = pd.DataFrame({"High": -par["Low"], "Low": -par["High"]}, index=par.index)
        ciclo = int(a.get("ciclo_ny", 18))
        casas = int(a.get("decimais", 2))
        ultimo = df.index[-1]
        ny = ultimo.tz_convert(M.NY)
        # níveis GEX do dia, levados ao preço do futuro quando a referência é o índice
        base = base_gex(dados, a, tf)
        g = (niv.get("niveis") or {}).get(a.get("gex")) or {}
        cw = g.get("cw") + base if g.get("cw") is not None else None
        pw = g.get("pw") + base if g.get("pw") is not None else None
        gf = g.get("gf") + base if g.get("gf") is not None else None
        hh, mm = map(int, CFG["toque_desde_ny"].split(":"))
        desde = ny.normalize().replace(hour=hh, minute=mm)
        if ny < desde:
            desde = desde - pd.Timedelta(days=1)
        desde = desde.tz_convert("UTC")
        toq_cw = M.gex_toques(df, cw, desde, CFG["zona_gex_pct"]) if cw else []
        toq_pw = M.gex_toques(df, pw, desde, CFG["zona_gex_pct"]) if pw else []

        mapas, principal_cap, eventos, alinh = [], None, [], {}
        for tfn in CFG["mapas"]:
            live, hist = M.live_capture(df, SEC[tfn], tfn, CFG["velas_por_mapa"], par, ciclo, casas)
            if tfn == CFG["mapa_principal"]:
                principal_cap = live
            if tfn in CFG["alinhamento"]:
                alinh[tfn] = live
            mapas.append({"tf": tfn, "cap": None if live is None else M.asdict(live)})
            eventos += [M.asdict(h) for h in hist]
        zonas = M.zona_key(df, cyc_h=ciclo)
        k4 = M.htf_keys(df.index[-1:], 14400, ciclo)[0] % 10_000
        ses = sessao(f"{(ciclo + 4 * int(k4)) % 24:02d}:00", ciclo)
        venda = checklist_lado("venda", df, principal_cap, alinh, zonas, cw, toq_cw, a["par_nome"], ciclo, casas, bool(a.get("gex")))
        compra = checklist_lado("compra", df, principal_cap, alinh, zonas, pw, toq_pw, a["par_nome"], ciclo, casas, bool(a.get("gex")))
        preco = float(df["Close"].iloc[-1])
        at = {
            "cod": cod, "nome": a["nome"], "preco": round(preco, casas), "ciclo_ny": ciclo, "decimais": casas, "ultima_vela": M.hora(ultimo),
            "gex": {"cw": cw and round(cw, casas), "gf": gf and round(gf, casas), "pw": pw and round(pw, casas), "base": round(base, casas),
                    "toques_cw": toq_cw, "toques_pw": toq_pw},
            "poc": M.perfil_dia(df, cyc_h=ciclo, casas=casas),
            "sessao4h": ses, "mapas": mapas, "venda": venda, "compra": compra,
            "zonas": [{"lado": "compra" if z.dir == 1 else "venda", "de": round(z.bL, casas), "ate": round(z.bH, casas),
                       "viva": z.live, "dentro": z.inZ, "toques": z.touch, "nasceu": M.hora(z.aT), "entrada": z.entrada_t}
                      for z in zonas[-6:]],
            "eventos": sorted(eventos, key=lambda e: e["c2_t"], reverse=True)[:8],
        }
        at["narrativa"] = N.gerar(at)
        saida["ativos"].append(at)
        # guarda os níveis do dia (já no preço do futuro) para o backtest usar o filtro GEX
        if data_niv and (cw or pw) and ny.strftime("%H:%M") >= "08:45":
            gh.setdefault(cod, {})[data_niv] = {"cw": cw and round(cw, 2), "pw": pw and round(pw, 2)}

        # alertas: CISD confirmado com captura de pé, e checklist completo
        for lado in (venda, compra):
            if lado["c2"] is None:
                continue
            for marco in ("cisd", "pronto"):
                feito = (lado["itens"][1]["ok"] if marco == "cisd" else lado["estado"] == "pronto")
                chave = f"{cod}|{lado['lado']}|{lado['c2']}|{marco}"
                if feito and chave not in enviados:
                    ok_txt = "\n".join(("✅ " if i["ok"] else "⬜ ") + i["txt"] for i in lado["itens"])
                    titulo = "CHECKLIST COMPLETO" if marco == "pronto" else "CISD confirmado"
                    msg = (f"<b>{a['nome']} · {lado['lado'].upper()} · {titulo}</b>\n{lado['pontos']}/{lado['total']} · preço {preco:.{casas}f}\n"
                           f"{ok_txt}\nAlvo (C1): {lado['alvo']}\n<i>Só leitura das regras do método. Não é recomendação. Dados com atraso.</i>")
                    if telegram(msg) or not os.environ.get("TELEGRAM_TOKEN"):
                        enviados.append(chave)
    dump_seguro(gh, GEXH, ensure_ascii=False, indent=1)
    dump_seguro(enviados[-300:], ENVIADOS, ensure_ascii=False, indent=0)
    if not isinstance(saida.get("ativos"), list) or not saida["ativos"]:
        raise SystemExit("checklist sem ativos: nao grava nem sobe")
    dump_seguro(saida, SAIDA, ensure_ascii=False, indent=1)
    with open(SAIDA, encoding="utf-8") as f:  # prova estilo navegador
        conferido = json.load(f, parse_constant=lambda c: (_ for _ in ()).throw(
            ValueError(f"checklist invalido: {c}")))
    if not isinstance(conferido.get("ativos"), list) or not conferido.get("gerado"):
        raise SystemExit("checklist gravado sem ativos/gerado: nao sobe")
    for at in saida["ativos"]:
        if "erro" in at:
            print(at["cod"], at["erro"]); continue
        print(f"{at['cod']} {at['preco']} ({at['ultima_vela']} NY) 4H={at['sessao4h']}")
        for m in at["mapas"]:
            c = m["cap"]
            print("  ", m["tf"], "-" if not c else f"{c['lado']} C2 {c['c2_t']} cisd={c['cisd_t']} alvo_ok={c['alvo_ok']} smt={c['smt']}")
        for lado in ("venda", "compra"):
            L = at[lado]
            print(f"   {lado}: {L['pontos']}/{L['total']} {L['estado']} | " + " | ".join(("✓ " if i['ok'] else "· ") + i["txt"] for i in L["itens"]))
        for z in at["zonas"]:
            print("   zona", z)


if __name__ == "__main__":
    main()
