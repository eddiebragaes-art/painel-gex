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

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(RAIZ, "monitor", "config.json"), encoding="utf-8"))
SAIDA = os.path.join(RAIZ, "docs", "checklist.json")
ENVIADOS = os.path.join(RAIZ, "monitor", "enviados.json")
NIVEIS = os.path.join(RAIZ, "docs", "niveis_dia.json")
SEC = {"15m": 900, "30m": 1800, "1H": 3600, "90m": 5400, "2H": 7200, "3H": 10800, "4H": 14400, "7H": 25200, "D": 86400}


def baixar(tickers: list[str], tf_min: int) -> dict[str, pd.DataFrame]:
    raw = yf.download(tickers, period="5d", interval=f"{tf_min}m", group_by="ticker", prepost=True,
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


def checklist_lado(lado, df, cap, zonas, nivel, toques, kz_agora, par_nome):
    venda = lado == "venda"
    wall = "Call Wall" if venda else "Put Wall"
    d = -1 if venda else 1
    its = []
    # 1 · GEX
    if nivel is None:
        its.append(item("gex", False, f"{wall}: sem nível do dia"))
    elif not toques:
        its.append(item("gex", False, f"{wall} {nivel:.2f}: ainda não tocou hoje"))
    else:
        n = len(toques)
        its.append(item("gex", n == 1, f"{wall} {nivel:.2f}: 1º toque {toques[0][-5:]}" + ("" if n == 1 else f" · já tocou {n} vezes")))
    # 2 · captura no mapa principal
    principal = CFG["mapa_principal"]
    if cap and cap.lado == lado:
        its.append(item("captura", True, f"{principal}: C2 de {lado} ({cap.c2_t[-5:]}) tomou {cap.varrido:.2f}"))
    else:
        its.append(item("captura", False, f"{principal}: sem captura de {lado} de pé"))
    # 3 · killzone: na hora do CISD, se já houve; senão, agora
    ok_cap = cap is not None and cap.lado == lado
    if ok_cap and cap.cisd_t:
        kz_c = M.em_killzone(pd.Timestamp(cap.cisd_t, tz=M.NY), CFG["killzones_ny"])
        its.append(item("killzone", kz_c is not None, f"CISD dentro da killzone {kz_c}" if kz_c else "CISD fora de killzone"))
    else:
        its.append(item("killzone", kz_agora is not None, f"Killzone: {kz_agora}" if kz_agora else "Fora de killzone"))
    # 4 · CISD
    ok_cap = cap is not None and cap.lado == lado
    if ok_cap and cap.cisd_t:
        its.append(item("cisd", True, f"CISD {CFG['tf_grafico_min']}m às {cap.cisd_t[-5:]} (nível {cap.cisd_nivel:.2f})"))
    elif ok_cap and cap.cisd_nivel is not None:
        its.append(item("cisd", False, f"Aguarda CISD {CFG['tf_grafico_min']}m: fechar {'abaixo' if venda else 'acima'} de {cap.cisd_nivel:.2f}"))
    else:
        its.append(item("cisd", False, f"CISD {CFG['tf_grafico_min']}m: aguarda captura"))
    # 5 · Zona Key
    vivas = [z for z in zonas if z.live and z.dir == d]
    dentro = [z for z in vivas if z.inZ]
    if dentro:
        z = dentro[-1]
        its.append(item("zona", True, f"Preço na Zona Key 🔑 {z.bL:.2f}–{z.bH:.2f}"))
    elif vivas:
        z = vivas[-1]
        its.append(item("zona", False, f"Zona Key 🔑 {z.bL:.2f}–{z.bH:.2f} viva, preço fora"))
    else:
        its.append(item("zona", False, "Sem Zona Key de " + lado + " viva"))
    # extras
    if ok_cap:
        its.append(item("smt", cap.smt, f"SMT com {par_nome}" if cap.smt else f"Sem SMT com {par_nome}", extra=True))
    nucleo = [i for i in its if not i["extra"]]
    pontos = sum(i["ok"] for i in nucleo)
    alvo = ok_cap and cap.alvo_ok
    estado = "alvo" if alvo else "pronto" if pontos == len(nucleo) else "armando" if pontos >= 3 else "aguardando"
    return {
        "lado": lado, "pontos": pontos, "total": len(nucleo), "estado": estado, "itens": its,
        "alvo": None if not ok_cap else round(cap.alvo, 2), "alvo_ok": bool(alvo),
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

    saida = {"gerado": datetime.now(timezone.utc).isoformat(timespec="seconds"), "fonte": "Yahoo Finance (atraso ~10 min)",
             "tf": f"{tf}m", "mapa_principal": CFG["mapa_principal"], "niveis_data": data_niv, "ativos": []}
    for cod, a in ativos.items():
        df = dados.get(a["yahoo"])
        if df is None or len(df) < 100:
            saida["ativos"].append({"cod": cod, "nome": a["nome"], "erro": "sem dados"})
            continue
        par = dados.get(a["par"])
        ultimo = df.index[-1]
        ny = ultimo.tz_convert(M.NY)
        # níveis GEX do dia, levados ao preço do futuro quando a referência é o índice
        base = base_gex(dados, a, tf)
        g = (niv.get("niveis") or {}).get(a["gex"]) or {}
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

        mapas, principal_cap, eventos = [], None, []
        for tfn in CFG["mapas"]:
            live, hist = M.live_capture(df, SEC[tfn], tfn, CFG["velas_por_mapa"], par)
            if tfn == CFG["mapa_principal"]:
                principal_cap = live
            mapas.append({"tf": tfn, "cap": None if live is None else M.asdict(live)})
            eventos += [M.asdict(h) for h in hist]
        zonas = M.zona_key(df)
        kz = M.em_killzone(ultimo + pd.Timedelta(minutes=tf), CFG["killzones_ny"])
        venda = checklist_lado("venda", df, principal_cap, zonas, cw, toq_cw, kz, a["par_nome"])
        compra = checklist_lado("compra", df, principal_cap, zonas, pw, toq_pw, kz, a["par_nome"])
        preco = float(df["Close"].iloc[-1])
        at = {
            "cod": cod, "nome": a["nome"], "preco": round(preco, 2), "ultima_vela": M.hora(ultimo),
            "gex": {"cw": cw and round(cw, 2), "gf": gf and round(gf, 2), "pw": pw and round(pw, 2), "base": round(base, 2),
                    "toques_cw": toq_cw, "toques_pw": toq_pw},
            "killzone": kz, "mapas": mapas, "venda": venda, "compra": compra,
            "zonas": [{"lado": "compra" if z.dir == 1 else "venda", "de": round(z.bL, 2), "ate": round(z.bH, 2),
                       "viva": z.live, "dentro": z.inZ, "toques": z.touch, "nasceu": M.hora(z.aT), "entrada": z.entrada_t}
                      for z in zonas[-6:]],
            "eventos": sorted(eventos, key=lambda e: e["c2_t"], reverse=True)[:8],
        }
        saida["ativos"].append(at)

        # alertas: CISD confirmado com captura de pé, e checklist completo
        for lado in (venda, compra):
            if lado["c2"] is None:
                continue
            for marco in ("cisd", "pronto"):
                feito = (lado["itens"][3]["ok"] if marco == "cisd" else lado["estado"] == "pronto")
                chave = f"{cod}|{lado['lado']}|{lado['c2']}|{marco}"
                if feito and chave not in enviados:
                    ok_txt = "\n".join(("✅ " if i["ok"] else "⬜ ") + i["txt"] for i in lado["itens"])
                    titulo = "CHECKLIST COMPLETO" if marco == "pronto" else "CISD confirmado"
                    msg = (f"<b>{a['nome']} · {lado['lado'].upper()} · {titulo}</b>\n{lado['pontos']}/{lado['total']} · preço {preco:.2f}\n"
                           f"{ok_txt}\nAlvo (C1): {lado['alvo']}\n<i>Só leitura das regras do método. Não é recomendação. Dados com atraso.</i>")
                    if telegram(msg) or not os.environ.get("TELEGRAM_TOKEN"):
                        enviados.append(chave)
    json.dump(enviados[-300:], open(ENVIADOS, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    json.dump(saida, open(SAIDA, "w", encoding="utf-8"), ensure_ascii=False, indent=1, default=str)
    for at in saida["ativos"]:
        if "erro" in at:
            print(at["cod"], at["erro"]); continue
        print(f"{at['cod']} {at['preco']} ({at['ultima_vela']} NY) kz={at['killzone']}")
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
