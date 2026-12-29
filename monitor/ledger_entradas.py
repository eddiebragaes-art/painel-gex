#!/usr/bin/env python3
"""Ledger persistente das entradas mecânicas do Balanço.

Problema que este módulo resolve: o Balanço era recalculado do zero a cada
rodada a partir das velas atuais do Yahoo. Se uma captura/CISD deixava de ser
reconhecida na rodada seguinte (vela revisada, captura principal trocada,
C2 fora dos candidatos vivos), a entrada simplesmente sumia da tela — inclusive
um loss já exibido — e o winrate "melhorava" sem aviso.

Regra do ledger: entrada vista uma vez NUNCA é apagada.
- Sumiu da fonte  -> fica com selo "invalidada" e o último resultado conhecido.
- Voltou/mudou    -> fica com selo "corrigida", revisão registrada e snapshot
                     inicial preservado para auditoria.
- Resultado já fechado num modo de saída é congelado: uma recomputação
  posterior não transforma loss exibido em take (nem o contrário); a versão
  nova fica guardada na revisão, não nos totais.

Este módulo não altera a lógica CRT/CISD: ele só funde a saída atual do
balanco.montar() com o ledger anterior (historico_resultados.json no R2).

Fase A da proposta revisao-sidney/PROPOSTA.md (aprovada 2026-12-29):
- Régua oficial de medição: saída 1:2 (`oficial: "r2"`); os outros modos
  continuam calculados como leituras não oficiais.
- Dia = pregão de futuros NY 18h→18h, recalculado do cisd_iso (entrada
  23:25 NY conta no pregão seguinte; correção de dia fica registrada).
- Ciclo de vida visível (`estado_vida`): aberta → r2_ok_objetivo_pendente
  → alvo_completo, com saídas stop/expirada. Transição gera evento em
  auditoria_eventos (um por transição) para o app avisar.
- Origem: `vista_ao_vivo` conta no oficial; `restaurada` (voltou do
  histórico sem ter sido exibida na época) fica fora do oficial até o
  mentor aprovar — aparece na visão Auditoria/Todos os sinais.
- Leitura de gestão com break-even (`gestao_be`), separada da medição.
- Camada executável (`executavel`): regra escrita atual = CISD confirmado
  com fonte ativa e vista ao vivo; filtros finos são decisão do mentor.
- Registro no nascimento (auditoria Sidney 29/12/2026): captura que morre
  antes do C2 fechar é adotada com selo "corrigida" e revisão própria, e
  sair da janela de emissão da fonte não a rebaixa nem apaga. As duas
  entradas readotadas da auditoria (GC venda 28/12 20:45 NY e GC compra
  29/12 08:10 NY) entram como vista_ao_vivo com selo de correção.
- Regras oficiais 29/12/2026 (captura antes do CISD; entrada a mercado no
  fechamento do CISD oficial; flip pós-stop só com captura nova): a fonte
  só emite em `entradas` o CISD oficial; CISD antes da captura vai para
  `observacoes` do balanço e NÃO é adotado pelo ledger. Entrada antiga do
  ledger que a fonte deixar de emitir por essas regras vira "invalidada"
  com selo (nunca some) — reescrever o histórico oficial é decisão do
  mentor, não deste módulo.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from json_seguro import dump_seguro  # noqa: E402

MODOS = ("media", "r2", "r3", "dol")
OFICIAL = "r2"                     # régua oficial de medição (1:2 fixo)
NY = ZoneInfo("America/New_York")
# Entrada adotada do histórico pré-ledger vista até N dias depois do pregão
# conta como vista_ao_vivo (ex.: loss 15:25 de 28/12 adotado em 29/12);
# mais antiga que isso é restaurada (ex.: leva de 14–16/12).
ORIGEM_TOLERANCIA_DIAS = 2
CAMPOS_NUCLEO = ("ativo", "mapa", "mapas", "dir", "dia", "c2_lbl", "cisd_iso",
                 "cisd_ny", "entrada", "stop", "dol", "risco_pts", "smt",
                 "nivel_cisd", "cisd_obs_iso", "oficial")
STATUS_ABERTOS = {"aberta", "aberta_parcial", None}
# Registro no nascimento (auditoria Sidney 29/12/2026): captura que morre
# antes do C2 fechar entra no ledger com selo de correção e nunca some.
# Readotada da lista auditada foi vista ao vivo pela equipe: conta no
# oficial como vista_ao_vivo, com primeira_vez_visto = momento da
# readotação (sem backfill disfarçado).
TIPOS_MORTA = ("captura_morreu_antes_c2_fechada", "readotada_correcao_registro")
SELO_MORTA = ("corrigida — captura morreu antes do C2 fechar; entrada "
              "registrada no nascimento do CISD e mantida no Balanço")
SELO_READOTADA = ("corrigida — entrada readotada após auditoria: foi vista "
                  "ao vivo e tinha sumido do registro; resultado mantido")


def _tem_revisao(e: dict, tipos) -> bool:
    return any(r.get("tipo") in tipos
               for r in (e.get("auditoria") or {}).get("revisoes") or [])


def _selo_morta(e: dict) -> str:
    return SELO_READOTADA if e.get("readotada_auditoria") else SELO_MORTA


def _snapshot(e: dict) -> dict:
    snap = {k: copy.deepcopy(e.get(k)) for k in CAMPOS_NUCLEO}
    snap["resultados"] = copy.deepcopy(e.get("resultados") or {})
    snap["niveis"] = copy.deepcopy(e.get("niveis"))
    return snap


def _ledger_id(e: dict) -> str:
    base = "|".join(str(e.get(k)) for k in ("ativo", "dir", "cisd_iso", "entrada", "stop"))
    return "led_" + hashlib.sha1(base.encode("utf-8")).hexdigest()[:16]


def _parse_iso(v):
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None


def _perto(a, b, risco=None) -> bool:
    if a is None or b is None:
        return False
    tol = max(0.05, abs(float(risco or 0)) * 0.25, abs(float(a)) * 0.0002)
    return abs(float(a) - float(b)) <= tol


def _mesma_entrada(prev: dict, atual: dict) -> bool:
    """Casa a entrada do ledger com a da rodada atual, mesmo se a fonte
    corrigiu o horário do CISD ou os níveis."""
    if prev.get("ativo") != atual.get("ativo") or prev.get("dir") != atual.get("dir"):
        return False
    if prev.get("cisd_iso") and prev.get("cisd_iso") == atual.get("cisd_iso"):
        return True
    tp, ta = _parse_iso(prev.get("cisd_iso")), _parse_iso(atual.get("cisd_iso"))
    if tp is None or ta is None or abs((ta - tp).total_seconds()) > 2 * 3600:
        return False
    risco = prev.get("risco_pts") or atual.get("risco_pts")
    return (_perto(prev.get("entrada"), atual.get("entrada"), risco)
            or _perto(prev.get("stop"), atual.get("stop"), risco))


def _mesma_perna(a: dict, b: dict) -> bool:
    """Mesma perna 7H+4H: mesmo ativo/lado e CISD/níveis coincidentes.
    Usado para fundir duplicatas adotadas do histórico (chave antiga
    ativo+cisd+mapa guardava 7H e 4H como duas entradas)."""
    if a.get("ativo") != b.get("ativo") or a.get("dir") != b.get("dir"):
        return False
    if a.get("cisd_iso") and a.get("cisd_iso") == b.get("cisd_iso"):
        return True
    ta, tb = _parse_iso(a.get("cisd_iso")), _parse_iso(b.get("cisd_iso"))
    if ta is None or tb is None or abs((ta - tb).total_seconds()) > 2 * 3600:
        return False
    risco = a.get("risco_pts") or b.get("risco_pts")
    return _perto(a.get("entrada"), b.get("entrada"), risco) and _perto(a.get("stop"), b.get("stop"), risco)


def _substituida(prev: dict, candidatas: list[dict]) -> dict | None:
    """Leitura revisada pela fonte antes da definitiva: entrada sem par na
    rodada, com oposta do mesmo ativo a <=60min entre as exibidas/ativas
    (ex.: GC venda 08:40 NY de 28/12 só no histórico × GC compra 08:55 NY
    exibida no Balanço). Se foi vista ao vivo durante o pregão
    (primeira_vez_visto <= fim do pregão), conta normalmente."""
    aud = prev.get("auditoria") or {}
    visto = _parse_iso(aud.get("primeira_vez_visto"))
    fim = _fim_pregao(prev.get("dia") or "")
    if visto is not None and fim is not None:
        if visto.tzinfo is None:
            visto = visto.replace(tzinfo=timezone.utc)
        if visto <= fim:
            return None
    tp = _parse_iso(prev.get("cisd_iso"))
    if tp is None:
        return None
    for a in candidatas:
        if a is prev or a.get("ativo") != prev.get("ativo") or a.get("dir") == prev.get("dir"):
            continue
        ta = _parse_iso(a.get("cisd_iso"))
        if ta is not None and abs((ta - tp).total_seconds()) <= 3600:
            return a
    return None


def _fechado(res: dict | None) -> bool:
    return bool(res) and res.get("r") is not None and res.get("status") not in STATUS_ABERTOS


def dia_pregao(cisd_iso) -> str | None:
    """Pregão de futuros NY 18h→18h, rotulado pela data NY do fechamento:
    15:25 NY de 28/12 → pregão 28/12; 23:25 NY de 28/12 → pregão 29/12."""
    t = _parse_iso(cisd_iso)
    if t is None:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return (t.astimezone(NY) - timedelta(hours=18) + timedelta(days=1)).strftime("%Y-%m-%d")


def _fim_pregao(dia: str, dias_extra: int = 0) -> datetime | None:
    """Fim do pregão `dia` (18h NY), opcionalmente + dias_extra pregões."""
    try:
        d = datetime.fromisoformat(str(dia)).date() + timedelta(days=dias_extra)
    except (TypeError, ValueError):
        return None
    return datetime(d.year, d.month, d.day, 18, 0, tzinfo=NY)


def _origem(e: dict, gerado: str) -> str:
    """vista_ao_vivo conta no oficial; restaurada fica fora até aprovação."""
    if e.get("origem") in ("vista_ao_vivo", "restaurada"):
        return e["origem"]
    aud = e.get("auditoria") or {}
    visto = _parse_iso(aud.get("primeira_vez_visto")) or _parse_iso(gerado)
    fim = _fim_pregao(e.get("dia") or "")
    if visto is None or fim is None:
        return "vista_ao_vivo"
    if visto.tzinfo is None:
        visto = visto.replace(tzinfo=timezone.utc)
    return "vista_ao_vivo" if visto <= fim + timedelta(days=ORIGEM_TOLERANCIA_DIAS) else "restaurada"


def _estado_vida(e: dict, gerado: str) -> str:
    """Ciclo de vida na régua oficial 1:2 + objetivo (DOL)."""
    res = e.get("resultados") or {}
    r2, dol = res.get("r2") or {}, res.get("dol") or {}
    if r2.get("status") == "loss":
        return "stop"
    if r2.get("status") == "take":
        return "alvo_completo" if dol.get("status") == "take" else "r2_ok_objetivo_pendente"
    # aberta: expira no fim do pregão seguinte ("não acontece nada")
    g, limite = _parse_iso(gerado), _fim_pregao(e.get("dia") or "", dias_extra=1)
    if g is not None and limite is not None:
        if g.tzinfo is None:
            g = g.replace(tzinfo=timezone.utc)
        if g > limite:
            return "expirada"
    return "aberta"


def _gestao_be(e: dict) -> dict:
    """Leitura de gestão separada: BE zero exato ao bater 1:2, correr ao DOL.
    Não altera a medição oficial."""
    res = e.get("resultados") or {}
    r2, dol, media = res.get("r2") or {}, res.get("dol") or {}, res.get("media") or {}
    if r2.get("status") == "loss":
        return {"status": "stop", "r": -1.0}
    if r2.get("status") != "take":
        return {"status": "aberta", "r": None}
    if dol.get("status") == "take":
        return {"status": "alvo_completo", "r": dol.get("r")}
    if media.get("status") == "take_parcial":
        return {"status": "be_zero", "r": 0.0}
    return {"status": "objetivo_pendente", "r": None}


def _enriquecer(e: dict, gerado: str) -> dict:
    """Campos derivados da Fase A, recalculados a cada rodada."""
    pregao = dia_pregao(e.get("cisd_iso"))
    if pregao:
        e["pregao"] = pregao
    e["origem"] = "vista_ao_vivo" if e.get("readotada_auditoria") else _origem(e, gerado)
    e["estado_vida"] = _estado_vida(e, gerado)
    e["gestao_be"] = _gestao_be(e)
    e["executavel"] = bool(e.get("estado_fonte") != "invalidada"
                           and e["origem"] == "vista_ao_vivo")
    e["oficial_r"] = (e.get("resultados") or {}).get(OFICIAL, {}).get("r") \
        if e["origem"] == "vista_ao_vivo" else None
    return e


def _corrigir_dia_pregao(e: dict, gerado: str) -> bool:
    """Dia oficial é o pregão NY 18h→18h recalculado do CISD. Se o dia
    gravado divergir, corrige com revisão registrada (nunca em silêncio)."""
    pregao = dia_pregao(e.get("cisd_iso"))
    if not pregao or e.get("dia") == pregao:
        return False
    aud = e.setdefault("auditoria", {})
    aud.setdefault("revisoes", []).append({
        "tipo": "dia_corrigido_pregao", "detectado_em": gerado,
        "antes": e.get("dia"), "depois": pregao,
    })
    e["dia"] = pregao
    return True


def _nucleo_difere(a: dict, b: dict) -> bool:
    for k in ("dia", "mapa", "cisd_iso", "entrada", "stop", "dol"):
        if a.get(k) != b.get(k):
            return True
    return sorted(a.get("mapas") or []) != sorted(b.get("mapas") or [])


def _nova_entrada(atual: dict, gerado: str) -> dict:
    e = copy.deepcopy(atual)
    e["ledger_id"] = atual.get("ledger_id") or _ledger_id(atual)
    e["estado_fonte"] = "ativa"
    e["selo_auditoria"] = None
    e["auditoria"] = {
        "primeira_vez_visto": gerado,
        "ultima_vez_visto": gerado,
        "ausente_desde": None,
        "snapshot_inicial": _snapshot(atual),
        "revisoes": [],
    }
    if atual.get("captura_morta_antes_c2") or atual.get("readotada_auditoria"):
        # Nasceu (ou foi readotada) já com a captura morta antes do C2
        # fechar: adota com selo de correção e revisão, nunca em silêncio.
        e["estado_fonte"] = "corrigida"
        e["selo_auditoria"] = _selo_morta(atual)
        e["auditoria"]["revisoes"].append({
            "tipo": "readotada_correcao_registro" if atual.get("readotada_auditoria")
                    else "captura_morreu_antes_c2_fechada",
            "detectado_em": gerado,
            "adotada_ja_morta": True,
            "snapshot_atual": _snapshot(atual),
        })
    return e


def _garantir_auditoria(e: dict, gerado: str) -> dict:
    """Entradas antigas do histórico (pré-ledger) ganham auditoria na adoção."""
    e = copy.deepcopy(e)
    e.setdefault("ledger_id", _ledger_id(e))
    aud = e.get("auditoria") or {}
    aud.setdefault("primeira_vez_visto", gerado)
    aud.setdefault("ultima_vez_visto", gerado)
    aud.setdefault("ausente_desde", None)
    aud.setdefault("snapshot_inicial", _snapshot(e))
    aud.setdefault("revisoes", [])
    e["auditoria"] = aud
    e.setdefault("estado_fonte", "ativa")
    e.setdefault("selo_auditoria", None)
    return e


def fundir(anteriores: list[dict], atuais: list[dict], gerado: str) -> tuple[list[dict], list[dict]]:
    """Funde ledger anterior + entradas da rodada. Nunca apaga.

    Retorna (entradas, eventos_de_auditoria_da_rodada). Eventos servem para
    notificar correção/invalidação no app (nada muda em silêncio).
    """
    atuais = [copy.deepcopy(e) for e in (atuais or [])]
    # Funde duplicatas da mesma perna adotadas do histórico (7H e 4H
    # separados pela chave antiga) — uma entrada só, mapas unidos.
    brutos: list[dict] = []
    for e in (anteriores or []):
        e = copy.deepcopy(e)
        dup = next((x for x in brutos if _mesma_perna(x, e)), None)
        if dup is None:
            brutos.append(e)
            continue
        for m in (e.get("mapas") or [e.get("mapa")]):
            if m and m not in (dup.get("mapas") or []):
                dup.setdefault("mapas", [dup.get("mapa")]).append(m)
        aud = dup.setdefault("auditoria", {})
        aud.setdefault("revisoes", []).append({
            "tipo": "duplicada_mesma_perna_fundida", "detectado_em": gerado,
            "mapa_fundido": e.get("mapa"), "cisd_iso": e.get("cisd_iso")})
    # Marca substituídas ANTES de carimbar auditoria: sem origem própria e
    # com oposta exibida na fonte, é restaurada (fora do oficial).
    casados = [e for e in brutos if any(_mesma_entrada(e, a) for a in atuais)]
    exibidas = atuais + [e for e in casados] + \
        [e for e in brutos if e.get("estado_fonte") == "ativa" and e.get("origem") == "vista_ao_vivo"]
    for e in brutos:
        if any(e is c for c in casados):
            continue
        sub = _substituida(e, exibidas)
        if sub is not None:
            e["origem"] = "restaurada"
            aud = e.setdefault("auditoria", {})
            aud.setdefault("revisoes", []).append({
                "tipo": "substituida_pela_fonte", "detectado_em": gerado,
                "substituida_por_cisd_iso": sub.get("cisd_iso"),
                "substituida_por_dir": sub.get("dir")})
    prevs = [_garantir_auditoria(e, gerado) for e in brutos]
    usados: set[int] = set()
    eventos: list[dict] = []
    saida: list[dict] = []

    def evento(tipo: str, e: dict):
        eventos.append({
            "ledger_id": e.get("ledger_id"), "tipo": tipo,
            "ativo": e.get("ativo"), "dir": e.get("dir"),
            "cisd_iso": e.get("cisd_iso"), "cisd_ny": e.get("cisd_ny"),
            "dia": e.get("dia"), "pregao": e.get("pregao") or e.get("dia"),
            "estado_vida": e.get("estado_vida"),
            "entrada": e.get("entrada"), "stop": e.get("stop"),
            "detectado_em": gerado,
        })

    def transicao(prev: dict, e: dict):
        """Um evento por transição do ciclo de vida (1:2 ok/alvo/stop/expirada)."""
        antes, depois = prev.get("estado_vida"), e.get("estado_vida")
        # antes=None é adoção pré-Fase-A: não notifica histórico (anti-backfill)
        if antes and depois and depois != "aberta" and antes != depois:
            evento(depois, e)

    for prev in prevs:
        idx = next((i for i, a in enumerate(atuais)
                    if i not in usados and _mesma_entrada(prev, a)), None)
        aud = prev["auditoria"]
        if idx is None:
            # Corrigida por captura morta/readotação: a fonte só emite na
            # janela do pregão (+ lista auditada na janela de registro);
            # sair da janela não rebaixa para invalidada nem apaga.
            if prev.get("estado_fonte") == "corrigida" and _tem_revisao(prev, TIPOS_MORTA):
                if not aud.get("ausente_desde"):
                    aud["ausente_desde"] = gerado
                    aud["revisoes"].append({
                        "tipo": "fonte_fora_da_janela_registro_mantido",
                        "detectado_em": gerado,
                    })
                antes = dict(prev)
                _corrigir_dia_pregao(prev, gerado)
                _enriquecer(prev, gerado)
                transicao(antes, prev)
                saida.append(prev)
                continue
            # Sumiu da fonte: mantém tudo como estava, com selo.
            if prev.get("estado_fonte") != "invalidada":
                prev["estado_fonte"] = "invalidada"
                prev["selo_auditoria"] = "invalidada — a fonte deixou de reconhecer esta entrada; resultado original mantido"
                aud["ausente_desde"] = gerado
                aud["revisoes"].append({
                    "tipo": "sumiu_da_fonte", "detectado_em": gerado,
                    "ultimo_snapshot_fonte": _snapshot(prev),
                })
                evento("invalidada", prev)
            antes = dict(prev)
            _corrigir_dia_pregao(prev, gerado)
            _enriquecer(prev, gerado)
            transicao(antes, prev)
            saida.append(prev)
            continue

        usados.add(idx)
        atual = atuais[idx]
        revisoes_novas = []
        if prev.get("estado_fonte") == "invalidada":
            revisoes_novas.append({
                "tipo": "reapareceu", "detectado_em": gerado,
                "ausente_desde": aud.get("ausente_desde"),
                "snapshot_atual": _snapshot(atual),
            })
            aud["ausente_desde"] = None
        if _nucleo_difere(prev, atual):
            revisoes_novas.append({
                "tipo": "nucleo_corrigido", "detectado_em": gerado,
                "antes": {k: prev.get(k) for k in CAMPOS_NUCLEO},
                "depois": {k: atual.get(k) for k in CAMPOS_NUCLEO},
            })
        if (atual.get("captura_morta_antes_c2") or atual.get("readotada_auditoria")) \
                and not _tem_revisao(prev, TIPOS_MORTA):
            # Estava ativa e a captura morreu antes do C2 fechar (ou é
            # readotação que casou com registro existente): selo de
            # correção uma vez, entrada mantida.
            revisoes_novas.append({
                "tipo": "readotada_correcao_registro" if atual.get("readotada_auditoria")
                        else "captura_morreu_antes_c2_fechada",
                "detectado_em": gerado,
                "adotada_ja_morta": False,
                "snapshot_atual": _snapshot(atual),
            })

        # Resultado fechado é congelado; divergência vira revisão, não total novo.
        resultados = copy.deepcopy(atual.get("resultados") or {})
        for modo in MODOS:
            res_prev = (prev.get("resultados") or {}).get(modo)
            res_atual = resultados.get(modo)
            if _fechado(res_prev):
                # Saída recomputada ANTERIOR à congelada (ex.: stop tocado
                # antes do take exibido, revelado por vela revisada/atraso):
                # a primeira saída real manda. Corrige com revisão e selo,
                # sem apagar o resultado original do histórico de auditoria.
                t_prev = _parse_iso(res_prev.get("saida_iso"))
                t_atual = _parse_iso((res_atual or {}).get("saida_iso"))
                if (_fechado(res_atual) and t_prev and t_atual and t_atual < t_prev
                        and res_atual.get("status") != res_prev.get("status")):
                    revisoes_novas.append({
                        "tipo": "resultado_corrigido_saida_anterior", "modo": modo,
                        "detectado_em": gerado,
                        "resultado_original": copy.deepcopy(res_prev),
                        "resultado_corrigido": copy.deepcopy(res_atual),
                    })
                    resultados[modo] = copy.deepcopy(res_atual)
                else:
                    if res_atual != res_prev:
                        revisoes_novas.append({
                            "tipo": "resultado_corrigido", "modo": modo,
                            "detectado_em": gerado,
                            "resultado_mantido": copy.deepcopy(res_prev),
                            "resultado_recomputado": copy.deepcopy(res_atual),
                        })
                    resultados[modo] = copy.deepcopy(res_prev)

        merged = copy.deepcopy(atual)
        merged["resultados"] = resultados
        merged["ledger_id"] = prev["ledger_id"]
        aud["ultima_vez_visto"] = gerado
        if revisoes_novas:
            aud["revisoes"].extend(revisoes_novas)
            merged["estado_fonte"] = "corrigida"
            merged["selo_auditoria"] = _selo_morta(atual) \
                if any(r["tipo"] in TIPOS_MORTA for r in revisoes_novas) \
                else "corrigida pela fonte — ver revisão; resultado fechado original mantido"
            evento("corrigida", merged)
        else:
            # Sem mudança material: mantém o selo histórico (corrigida continua
            # corrigida), só volta a ativa quem nunca teve revisão.
            merged["estado_fonte"] = prev.get("estado_fonte") if prev.get("estado_fonte") == "corrigida" else "ativa"
            merged["selo_auditoria"] = prev.get("selo_auditoria") if merged["estado_fonte"] == "corrigida" else None
        merged["auditoria"] = aud
        if "origem" in prev:
            merged["origem"] = prev["origem"]
        if _corrigir_dia_pregao(merged, gerado) and merged.get("estado_fonte") == "ativa":
            merged["estado_fonte"] = "corrigida"
            merged["selo_auditoria"] = "corrigida pela fonte — ver revisão; resultado fechado original mantido"
            evento("corrigida", merged)
        _enriquecer(merged, gerado)
        transicao(prev, merged)
        saida.append(merged)

    for i, atual in enumerate(atuais):
        if i not in usados:
            nova = _nova_entrada(atual, gerado)
            # origem decidida em _enriquecer pela primeira_vez_visto:
            # captura antiga revelada por correção de registro = restaurada
            # (fora do oficial), não backfill disfarçado de vista ao vivo.
            _corrigir_dia_pregao(nova, gerado)
            _enriquecer(nova, gerado)
            if nova.get("estado_fonte") == "corrigida" and _tem_revisao(nova, TIPOS_MORTA):
                evento("corrigida", nova)  # readotação/morte avisada, não silenciosa
            saida.append(nova)

    saida.sort(key=lambda e: (str(e.get("cisd_iso") or ""), str(e.get("ledger_id") or "")))
    return saida, eventos


def aplicar_no_balanco(balanco: dict, anteriores: list[dict], gerado: str,
                       janela_dias: int = 45) -> tuple[dict, list[dict], list[dict]]:
    """Retorna (balanco_publicavel, ledger_completo, eventos).

    O ledger completo vai para historico_resultados.json (sem corte). O
    balanco embutido leva só a janela recente para não crescer sem limite;
    entradas invalidadas/corrigidas recentes continuam visíveis com selo.
    """
    ledger, eventos = fundir(anteriores, balanco.get("entradas") or [], gerado)
    hoje = balanco.get("hoje")
    if hoje:
        corte = (datetime.fromisoformat(hoje) - timedelta(days=janela_dias)).date().isoformat()
        visiveis = [e for e in ledger if str(e.get("dia") or "") >= corte]
    else:
        visiveis = ledger
    novo = dict(balanco)
    novo["entradas"] = visiveis
    dias = sorted({e["dia"] for e in visiveis if e.get("dia")})
    novo["desde"] = dias[0] if dias else balanco.get("desde")
    novo["oficial"] = OFICIAL
    hoje_pregao = dia_pregao(gerado) or hoje
    if hoje_pregao:
        novo["hoje"] = hoje_pregao
        ini, fim = _fim_pregao(hoje_pregao, dias_extra=-1), _fim_pregao(hoje_pregao)
        novo["pregao"] = {
            "dia": hoje_pregao,
            "inicio_iso": ini.isoformat() if ini else None,
            "fim_iso": fim.isoformat() if fim else None,
            "rotulo": f"Pregão · {hoje_pregao[8:]}/{hoje_pregao[5:7]} (18h NY → 18h NY)",
        }
    novo["ledger"] = {
        "versao": 2,
        "regra": "entrada vista nunca é apagada; sumiu=invalidada, mudou=corrigida, resultado fechado congelado",
        "oficial": OFICIAL,
        "total_ledger": len(ledger),
        "invalidadas": sum(1 for e in ledger if e.get("estado_fonte") == "invalidada"),
        "corrigidas": sum(1 for e in ledger if e.get("estado_fonte") == "corrigida"),
        "restauradas_fora_do_oficial": sum(1 for e in ledger if e.get("origem") == "restaurada"),
    }
    novo["auditoria_eventos"] = eventos
    return novo, ledger, eventos


# ── CLI (rodar entre crt_monitor.py e o upload para o R2) ───────────────────
def _baixar_ledger_r2() -> list[dict] | None:
    """Ledger anterior do cofre. None = sem env R2 (modo local).
    Erro que não seja 'objeto não existe' levanta exceção: publicar um
    balanço sem o ledger anterior reintroduziria o bug de apagar entradas,
    então a rodada deve falhar fechada e NÃO subir dados novos."""
    faltam = [v for v in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
              if not os.environ.get(v)]
    if faltam:
        return None
    import boto3
    from botocore.config import Config
    s3 = boto3.client(
        "s3",
        endpoint_url=f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        region_name="auto",
        config=Config(retries={"max_attempts": 3}),
    )
    try:
        obj = s3.get_object(Bucket=os.environ.get("R2_BUCKET", "painel-dados"),
                            Key="historico_resultados.json")
    except Exception as exc:  # noqa: BLE001
        codigo = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
        if codigo in ("NoSuchKey", "404", "NotFound"):
            return []
        raise
    return json.loads(obj["Body"].read().decode("utf-8")).get("entradas") or []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ledger persistente das entradas do Balanço")
    ap.add_argument("--docs", default="docs", help="pasta com balanco.json/crt_monitor.json")
    ap.add_argument("--sem-r2", action="store_true", help="usar só o historico local")
    args = ap.parse_args(argv)
    docs = args.docs

    with open(os.path.join(docs, "balanco.json"), encoding="utf-8") as f:
        balanco = json.load(f)
    gerado = balanco.get("gerado") or datetime.now(timezone.utc).isoformat(timespec="seconds")

    anteriores = None if args.sem_r2 else _baixar_ledger_r2()
    if anteriores is None:  # modo local: reserva é o historico já em docs/
        caminho = os.path.join(docs, "historico_resultados.json")
        anteriores = []
        if os.path.exists(caminho):
            with open(caminho, encoding="utf-8") as f:
                anteriores = json.load(f).get("entradas") or []

    novo_balanco, ledger, eventos = aplicar_no_balanco(balanco, anteriores, gerado)

    historico = {
        "gerado": gerado,
        "desde": ledger[0]["dia"] if ledger else None,
        "ate": ledger[-1]["dia"] if ledger else None,
        "ledger_versao": 2,
        "oficial": OFICIAL,
        "entradas": ledger,
    }
    with open(os.path.join(docs, "historico_resultados.json"), "w", encoding="utf-8") as f:
        dump_seguro(historico, f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(docs, "balanco.json"), "w", encoding="utf-8") as f:
        dump_seguro(novo_balanco, f, ensure_ascii=False, separators=(",", ":"))

    crt_path = os.path.join(docs, "crt_monitor.json")
    if os.path.exists(crt_path):
        with open(crt_path, encoding="utf-8") as f:
            crt = json.load(f)
        crt["balanco"] = novo_balanco
        with open(crt_path, "w", encoding="utf-8") as f:
            dump_seguro(crt, f, ensure_ascii=False, separators=(",", ":"))

    print(f"ledger: {len(ledger)} entradas guardadas, "
          f"{novo_balanco['ledger']['invalidadas']} invalidadas, "
          f"{novo_balanco['ledger']['corrigidas']} corrigidas, "
          f"{len(eventos)} evento(s) de auditoria nesta rodada")
    return 0


if __name__ == "__main__":
    sys.exit(main())
