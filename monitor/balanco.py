"""Balanço do dia (interno): quantifica as entradas mecânicas dos principais.

Premissas v1 (declaradas na tela; o usuário vai corrigir):
- Entradas: capturas principais de GC/NQ/YM nos mapas 7H e 4H com CISD
  confirmado. Mesma perna em 7H+4H (mesmo ativo/direção e mesmo horário de
  CISD, mesmo nível de entrada ou mesmo stop) conta UMA vez, preferindo 7H.
- Entrada = nível do CISD; stop = extremo do C2; risco = |entrada-stop|.
- A simulação começa na vela de 5m SEGUINTE ao fechamento que confirmou o
  CISD (a entrada só é conhecida nesse fechamento).
- Saídas: 1:2 (+2R), 1:3 (+3R), DOL (extremo oposto do C1) e promediada
  (metade no 1:2, metade buscando 1:3 com stop no zero a zero depois do 1:2).
- Mesma vela tocando stop e alvo: conservador, conta o STOP primeiro.
- Entrada aberta não soma no realizado; mostra o R atual pelo último preço.
Não é recomendação de investimento; é balanço interno de estudo.
"""
from __future__ import annotations

import pandas as pd

PRINCIPAIS = ("GC", "NQ", "YM")
MAPAS_BALANCO = ("7H", "4H")
NY = "America/New_York"


def _tocou(hi: float, lo: float, nivel: float) -> bool:
    return lo <= nivel <= hi


def simular(df: pd.DataFrame, dir_: int, cisd_t: pd.Timestamp, entrada: float,
            stop: float, dol: float) -> dict:
    """Simula as 4 saídas nas velas de 5m após o CISD. Retorna resultados por modo."""
    risco = abs(entrada - stop)
    if risco <= 0 or df is None or df.empty:
        return {}
    sinal = 1 if dir_ > 0 else -1
    alvos = {"r2": entrada + sinal * 2 * risco, "r3": entrada + sinal * 3 * risco, "dol": dol}
    r_dol = sinal * (dol - entrada) / risco
    # eventos: primeira vela que toca cada nível (stop primeiro se mesma vela)
    ev: dict[str, pd.Timestamp | None] = {"stop": None, "r2": None, "r3": None, "dol": None, "be": None}
    seg = df[df.index > cisd_t]
    for t, row in seg.iterrows():
        hi, lo = float(row["High"]), float(row["Low"])
        # zero a zero só vale DEPOIS de realizar metade no 1:2 (vela anterior,
        # ou a mesma vela do 1:2 voltando à entrada: conta +1R, conservador)
        if ev["r2"] is not None and ev["be"] is None and _tocou(hi, lo, entrada):
            ev["be"] = t
        tocou_stop = _tocou(hi, lo, stop)
        novos = [k for k, v in alvos.items() if ev[k] is None and _tocou(hi, lo, v)]
        if tocou_stop and ev["stop"] is None:
            ev["stop"] = t
            # conservador: alvo na mesma vela do stop não conta
            break
        for k in novos:
            ev[k] = t
        if "r2" in novos and ev["be"] is None and _tocou(hi, lo, entrada):
            ev["be"] = t
        if ev["r3"] is not None and ev["dol"] is not None:
            break
    preco = float(df["Close"].iloc[-1])
    r_atual = sinal * (preco - entrada) / risco

    def iso(t):
        return t.isoformat() if t is not None else None

    def modo_alvo(chave: str, r_win: float) -> dict:
        if ev[chave] is not None and (ev["stop"] is None or ev[chave] < ev["stop"]):
            return {"status": "take", "r": round(r_win, 3), "saida_iso": iso(ev[chave])}
        if ev["stop"] is not None:
            return {"status": "loss", "r": -1.0, "saida_iso": iso(ev["stop"])}
        return {"status": "aberta", "r": None, "r_atual": round(r_atual, 3), "saida_iso": None}

    # promediada: metade 1:2 + metade 1:3 com zero a zero após o 1:2
    if ev["r2"] is None:
        media = ({"status": "loss", "r": -1.0, "saida_iso": iso(ev["stop"])}
                 if ev["stop"] is not None else
                 {"status": "aberta", "r": None, "r_atual": round(r_atual, 3), "saida_iso": None})
    elif ev["r3"] is not None and (ev["be"] is None or ev["r3"] < ev["be"]) and \
            (ev["stop"] is None or ev["r3"] < ev["stop"]):
        media = {"status": "take", "r": 2.5, "saida_iso": iso(ev["r3"])}
    elif ev["be"] is not None or ev["stop"] is not None:
        # voltou ao zero a zero (ou ao stop) depois de realizar metade no 1:2: +1R
        t_saida = min([x for x in (ev["be"], ev["stop"]) if x is not None])
        media = {"status": "take_parcial", "r": 1.0, "saida_iso": iso(t_saida)}
    else:
        media = {"status": "aberta_parcial", "r": None,
                 "r_atual": round(1.0 + 0.5 * r_atual, 3), "saida_iso": None}

    return {
        "r2": modo_alvo("r2", 2.0),
        "r3": modo_alvo("r3", 3.0),
        "media": media,
        "dol": modo_alvo("dol", r_dol),
        "niveis": {"r2": round(alvos["r2"], 4), "r3": round(alvos["r3"], 4),
                   "dol": round(dol, 4), "r_dol": round(r_dol, 3)},
        "preco_atual": round(preco, 4),
    }


def _mesma_perna(a: dict, b: dict) -> bool:
    if a["ativo"] != b["ativo"] or a["dir"] != b["dir"]:
        return False
    if a["cisd_iso"] == b["cisd_iso"]:
        return True
    # Nível/stop coincidentes só fundem dentro de 2h (mesma perna 7H+4H,
    # mesma janela do ledger). Sem janela, uma entrada nova com stop igual
    # ao de outra antiga era engolida pelo dedupe e sumia (YM 29/12 04:20 NY,
    # stop 50.705 igual ao de 28/12) — auditoria Sidney 29/12/2026.
    dt = abs((pd.Timestamp(a["cisd_iso"]) - pd.Timestamp(b["cisd_iso"])).total_seconds())
    return dt <= 2 * 3600 and (abs(a["entrada"] - b["entrada"]) <= 0.01
                               or abs(a["stop"] - b["stop"]) <= 0.01)


def dedupe(entradas: list[dict]) -> list[dict]:
    """Uma entrada por perna; 7H tem preferência sobre 4H."""
    ordem = {m: i for i, m in enumerate(MAPAS_BALANCO)}
    ordenadas = sorted(entradas, key=lambda e: (ordem.get(e["mapa"], 9), e["cisd_iso"]))
    out: list[dict] = []
    for e in ordenadas:
        dup = next((x for x in out if _mesma_perna(x, e)), None)
        if dup is not None:
            if e["mapa"] not in dup["mapas"]:
                dup["mapas"].append(e["mapa"])
            for flag in ("captura_morta_antes_c2", "readotada_auditoria"):
                dup[flag] = bool(dup.get(flag) or e.get(flag))
            continue
        e = dict(e)
        e["mapas"] = [e["mapa"]]
        out.append(e)
    return sorted(out, key=lambda e: e["cisd_iso"])


def montar(registros: list[dict], series: dict[str, pd.DataFrame], gerado_iso: str,
           hoje_pregao: str) -> dict:
    """registros enriquecidos do crt_monitor + séries 5m -> docs/balanco.json."""
    brutas = []
    for r in registros:
        if r["ativo"] not in PRINCIPAIS or r["mapa"] not in MAPAS_BALANCO:
            continue
        if r.get("entrada") is None or r.get("stop") is None or r.get("dol") is None:
            continue
        brutas.append({
            "ativo": r["ativo"], "mapa": r["mapa"], "dir": r["dir"], "dia": r["dia"],
            "c2_lbl": r.get("c2_lbl"), "cisd_iso": r["cisd_iso"],
            "cisd_ny": pd.Timestamp(r["cisd_iso"]).tz_convert(NY).strftime("%H:%M"),
            "entrada": round(float(r["entrada"]), 4), "stop": round(float(r["stop"]), 4),
            "dol": round(float(r["dol"]), 4), "smt": r.get("smt"),
            "captura_morta_antes_c2": bool(r.get("captura_morta_antes_c2")),
            "readotada_auditoria": bool(r.get("readotada_auditoria")),
        })
    entradas = []
    for e in dedupe(brutas):
        df = series.get(e["ativo"])
        sim = simular(df, e["dir"], pd.Timestamp(e["cisd_iso"]), e["entrada"], e["stop"], e["dol"]) \
            if df is not None else {}
        if not sim:
            continue
        e["risco_pts"] = round(abs(e["entrada"] - e["stop"]), 4)
        e["resultados"] = {k: sim[k] for k in ("r2", "r3", "media", "dol")}
        e["niveis"] = sim["niveis"]
        e["preco_atual"] = sim["preco_atual"]
        entradas.append(e)
    dias = sorted({e["dia"] for e in entradas})
    return {
        "gerado": gerado_iso,
        "hoje": hoje_pregao,
        "desde": dias[0] if dias else None,
        "principais": list(PRINCIPAIS),
        "mapas": list(MAPAS_BALANCO),
        "oficial": "r2",
        "premissas": {
            "entrada": "nivel_cisd", "stop": "extremo_c2", "inicio_simulacao": "vela_seguinte_ao_cisd",
            "mesma_vela": "stop_primeiro", "promediada": "metade_1_2_metade_1_3_zero_a_zero",
            "aberta": "fora_do_realizado",
            "oficial": "saida_1_2_fixo", "dia": "pregao_ny_18h_18h",
            "outras_leituras": "1_3_promediada_dol_nao_oficiais",
        },
        "entradas": entradas,
    }
