"""Balanço do dia (interno): quantifica as entradas mecânicas dos principais.

Premissas (regras aprovadas pelo usuário em 29/12/2026, auditoria Sidney):
- Entradas OFICIAIS: capturas de GC/NQ/YM nos mapas 7H e 4H com CISD
  oficial — captura completa antes do CISD (regra 1, ver crt_monitor).
  CISD confirmado antes de a captura validar é só observação: vai para
  `observacoes`, fora de `entradas`/ledger/oficial, com resultado simulado
  para auditoria. Mesma perna em 7H+4H (mesmo ativo/direção e mesmo horário
  de CISD, mesma entrada ou mesmo stop dentro de 2h) conta UMA vez,
  preferindo a versão oficial e depois 7H.
- Entrada oficial = a mercado no fechamento da vela do CISD oficial
  (regra 2); stop = extremo do C2 congelado nesse fechamento;
  risco = |entrada-stop|; alvo recalculado da entrada. `nivel_cisd`
  preserva o nível do CISD para auditoria.
- Flip pós-stop (regra 3): entrada contrária cuja captura é a MESMA vela
  C2 da entrada oficial stopada (CISD contrário sem captura nova) é
  rebaixada para observação. Captura nova (C2 novo) + CISD novo oficial
  pode gerar o flip.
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
    # Mesmo CISD observado = mesma perna, mesmo se o CISD oficial (regra 1)
    # oficializou em horários diferentes no 7H e no 4H (ex.: NQ venda
    # 28/12 22:45 NY: 4H oficial às 22:45, 7H só às 01:45 — sem isto a
    # perna contava duas vezes).
    if a.get("cisd_obs_iso") and a["cisd_obs_iso"] == b.get("cisd_obs_iso"):
        return True
    dt = abs((pd.Timestamp(a["cisd_iso"]) - pd.Timestamp(b["cisd_iso"])).total_seconds())
    # Mesmo nível do CISD + mesmo stop dentro de 12h: mesma perna 7H+4H com
    # oficialização defasada. A entrada a mercado (regra 2) difere entre os
    # mapas, então ela não serve mais de identidade sozinha.
    if dt <= 12 * 3600 and a.get("nivel_cisd") is not None and b.get("nivel_cisd") is not None \
            and abs(a["nivel_cisd"] - b["nivel_cisd"]) <= 0.01 \
            and abs(a["stop"] - b["stop"]) <= 0.01:
        return True
    # Entrada/stop coincidentes só fundem dentro de 2h (mesma janela do
    # ledger). Sem janela, uma entrada nova com stop igual ao de outra
    # antiga era engolida pelo dedupe e sumia (YM 29/12 04:20 NY,
    # stop 50.705 igual ao de 28/12) — auditoria Sidney 29/12/2026.
    return dt <= 2 * 3600 and (abs(a["entrada"] - b["entrada"]) <= 0.01
                               or abs(a["stop"] - b["stop"]) <= 0.01)


def dedupe(entradas: list[dict]) -> list[dict]:
    """Uma entrada por perna; oficial tem preferência sobre observação
    (mesma perna oficial num mapa e observação no outro conta oficial,
    com os níveis do CISD oficial) e 7H sobre 4H."""
    ordem = {m: i for i, m in enumerate(MAPAS_BALANCO)}
    ordenadas = sorted(entradas, key=lambda e: (not e.get("oficial", True),
                                                ordem.get(e["mapa"], 9), e["cisd_iso"]))
    out: list[dict] = []
    for e in ordenadas:
        dup = next((x for x in out if _mesma_perna(x, e)), None)
        if dup is not None:
            if e["mapa"] not in dup["mapas"]:
                dup["mapas"].append(e["mapa"])
            if e.get("c2_iso"):
                dup.setdefault("c2_isos", {})[e["mapa"]] = e["c2_iso"]
            for flag in ("captura_morta_antes_c2", "readotada_auditoria"):
                dup[flag] = bool(dup.get(flag) or e.get(flag))
            if e.get("observacao"):
                dup["teve_observacao"] = True
            continue
        e = dict(e)
        e["mapas"] = [e["mapa"]]
        e["c2_isos"] = {e["mapa"]: e["c2_iso"]} if e.get("c2_iso") else {}
        out.append(e)
    return sorted(out, key=lambda e: e["cisd_iso"])


def _flip_sem_captura_nova(e: dict, oficiais: list[dict]) -> bool:
    """Regra 3: flip pós-stop sem captura nova. True se existe entrada
    oficial anterior do mesmo ativo, direção contrária, stopada (loss 1:2)
    antes deste CISD, cuja captura é a mesma vela C2 (mesmo mapa) desta.
    CISD contrário sozinho não vira entrada; captura nova + CISD novo, sim."""
    for p in oficiais:
        if p is e or p["ativo"] != e["ativo"] or p["dir"] == e["dir"]:
            continue
        r2 = (p.get("resultados") or {}).get("r2") or {}
        if r2.get("status") != "loss" or not r2.get("saida_iso"):
            continue
        if not (r2["saida_iso"] <= e["cisd_iso"]):
            continue
        c2_p, c2_e = p.get("c2_isos") or {}, e.get("c2_isos") or {}
        if any(c2_p.get(m) and c2_p.get(m) == c2_e.get(m) for m in c2_e):
            return True
    return False


def montar(registros: list[dict], series: dict[str, pd.DataFrame], gerado_iso: str,
           hoje_pregao: str) -> dict:
    """registros enriquecidos do crt_monitor + séries 5m -> docs/balanco.json."""
    brutas = []
    for r in registros:
        if r["ativo"] not in PRINCIPAIS or r["mapa"] not in MAPAS_BALANCO:
            continue
        if r.get("entrada") is None or r.get("stop") is None or r.get("dol") is None:
            continue
        oficial = bool(r.get("oficial", True))
        brutas.append({
            "ativo": r["ativo"], "mapa": r["mapa"], "dir": r["dir"], "dia": r["dia"],
            "c2_lbl": r.get("c2_lbl"), "c2_iso": r.get("c2_iso"), "cisd_iso": r["cisd_iso"],
            "cisd_obs_iso": r.get("cisd_obs_iso"),
            "cisd_ny": pd.Timestamp(r["cisd_iso"]).tz_convert(NY).strftime("%H:%M"),
            "entrada": round(float(r["entrada"]), 4), "stop": round(float(r["stop"]), 4),
            "nivel_cisd": round(float(r["nivel_cisd"]), 4) if r.get("nivel_cisd") is not None else None,
            "dol": round(float(r["dol"]), 4), "smt": r.get("smt"),
            "oficial": oficial, "observacao": not oficial,
            "motivo_observacao": r.get("motivo_observacao"),
            "captura_valida_no_cisd_obs": r.get("captura_valida_no_cisd_obs"),
            "captura_morta_antes_c2": bool(r.get("captura_morta_antes_c2")),
            "readotada_auditoria": bool(r.get("readotada_auditoria")),
        })
    simuladas = []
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
        simuladas.append(e)
    # Regra 3: flip pós-stop só com captura nova + CISD novo.
    oficiais = [e for e in simuladas if e.get("oficial", True)]
    for e in oficiais:
        if _flip_sem_captura_nova(e, oficiais):
            e["oficial"], e["observacao"] = False, True
            e["motivo_observacao"] = "flip_pos_stop_sem_captura_nova"
    entradas = [e for e in simuladas if e.get("oficial", True)]
    observacoes = [e for e in simuladas if not e.get("oficial", True)]
    dias = sorted({e["dia"] for e in entradas})
    return {
        "gerado": gerado_iso,
        "hoje": hoje_pregao,
        "desde": dias[0] if dias else None,
        "principais": list(PRINCIPAIS),
        "mapas": list(MAPAS_BALANCO),
        "oficial": "r2",
        "premissas": {
            "captura_antes_do_cisd": "cisd_oficial_so_com_captura_valida_no_cruzamento",
            "cisd_antes_da_captura": "so_observacao_fora_do_oficial",
            "entrada": "mercado_fechamento_vela_cisd_oficial",
            "stop": "extremo_c2_congelado_no_cisd_oficial",
            "flip_pos_stop": "so_com_captura_nova_e_cisd_novo",
            "inicio_simulacao": "vela_seguinte_ao_cisd",
            "mesma_vela": "stop_primeiro", "promediada": "metade_1_2_metade_1_3_zero_a_zero",
            "aberta": "fora_do_realizado",
            "oficial": "saida_1_2_fixo", "dia": "pregao_ny_18h_18h",
            "outras_leituras": "1_3_promediada_dol_nao_oficiais",
        },
        "entradas": entradas,
        "observacoes": observacoes,
    }
