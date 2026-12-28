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
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone

MODOS = ("media", "r2", "r3", "dol")
CAMPOS_NUCLEO = ("ativo", "mapa", "mapas", "dir", "dia", "c2_lbl", "cisd_iso",
                 "cisd_ny", "entrada", "stop", "dol", "risco_pts", "smt")
STATUS_ABERTOS = {"aberta", "aberta_parcial", None}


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


def _fechado(res: dict | None) -> bool:
    return bool(res) and res.get("r") is not None and res.get("status") not in STATUS_ABERTOS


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
    prevs = [_garantir_auditoria(e, gerado) for e in (anteriores or [])]
    atuais = [copy.deepcopy(e) for e in (atuais or [])]
    usados: set[int] = set()
    eventos: list[dict] = []
    saida: list[dict] = []

    def evento(tipo: str, e: dict):
        eventos.append({
            "ledger_id": e.get("ledger_id"), "tipo": tipo,
            "ativo": e.get("ativo"), "dir": e.get("dir"),
            "cisd_iso": e.get("cisd_iso"), "cisd_ny": e.get("cisd_ny"),
            "dia": e.get("dia"), "detectado_em": gerado,
        })

    for prev in prevs:
        idx = next((i for i, a in enumerate(atuais)
                    if i not in usados and _mesma_entrada(prev, a)), None)
        aud = prev["auditoria"]
        if idx is None:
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

        # Resultado fechado é congelado; divergência vira revisão, não total novo.
        resultados = copy.deepcopy(atual.get("resultados") or {})
        for modo in MODOS:
            res_prev = (prev.get("resultados") or {}).get(modo)
            res_atual = resultados.get(modo)
            if _fechado(res_prev):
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
            merged["selo_auditoria"] = "corrigida pela fonte — ver revisão; resultado fechado original mantido"
            evento("corrigida", merged)
        else:
            # Sem mudança material: mantém o selo histórico (corrigida continua
            # corrigida), só volta a ativa quem nunca teve revisão.
            merged["estado_fonte"] = prev.get("estado_fonte") if prev.get("estado_fonte") == "corrigida" else "ativa"
            merged["selo_auditoria"] = prev.get("selo_auditoria") if merged["estado_fonte"] == "corrigida" else None
        merged["auditoria"] = aud
        saida.append(merged)

    for i, atual in enumerate(atuais):
        if i not in usados:
            saida.append(_nova_entrada(atual, gerado))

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
    novo["ledger"] = {
        "versao": 1,
        "regra": "entrada vista nunca é apagada; sumiu=invalidada, mudou=corrigida, resultado fechado congelado",
        "total_ledger": len(ledger),
        "invalidadas": sum(1 for e in ledger if e.get("estado_fonte") == "invalidada"),
        "corrigidas": sum(1 for e in ledger if e.get("estado_fonte") == "corrigida"),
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
        "ledger_versao": 1,
        "entradas": ledger,
    }
    with open(os.path.join(docs, "historico_resultados.json"), "w", encoding="utf-8") as f:
        json.dump(historico, f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(docs, "balanco.json"), "w", encoding="utf-8") as f:
        json.dump(novo_balanco, f, ensure_ascii=False, separators=(",", ":"))

    crt_path = os.path.join(docs, "crt_monitor.json")
    if os.path.exists(crt_path):
        with open(crt_path, encoding="utf-8") as f:
            crt = json.load(f)
        crt["balanco"] = novo_balanco
        with open(crt_path, "w", encoding="utf-8") as f:
            json.dump(crt, f, ensure_ascii=False, separators=(",", ":"))

    print(f"ledger: {len(ledger)} entradas guardadas, "
          f"{novo_balanco['ledger']['invalidadas']} invalidadas, "
          f"{novo_balanco['ledger']['corrigidas']} corrigidas, "
          f"{len(eventos)} evento(s) de auditoria nesta rodada")
    return 0


if __name__ == "__main__":
    sys.exit(main())
