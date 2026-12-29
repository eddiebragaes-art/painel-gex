#!/usr/bin/env python3
"""Acumula o histórico de resultados do Balanço para a aba Resultados.

O balanco embutido no crt_monitor.json guarda só uma janela curta (~2 semanas)
e o passado some quando a janela anda. Este robô roda depois do crt_monitor.py,
baixa o historico_resultados.json atual do cofre privado (R2), funde as
entradas do balanco atual e grava docs/historico_resultados.json para o
upload_r2.py subir de volta. Merge idempotente por ativo+cisd_iso+mapa:
rodar de novo não duplica, e a versão mais fresca da entrada sobrescreve a
antiga (resultado progride: aberta -> take_parcial -> take/loss).

Persistência é SÓ no R2 privado — nada de histórico em monitor/ nem commit de
docs/*.json (o repo é público; dados dos alunos ficam no cofre).

Entradas entram no histórico quando pelo menos um modo de saída fechou
(status != "aberta" com r preenchido); a tela filtra por modo. Entrada ainda
aberta em todos os modos fica fora até fechar algo.

Uso: python monitor/historico_resultados.py [--sem-r2]
Env R2 (secrets do Actions): R2_ACCOUNT_ID, R2_ACCESS_KEY_ID,
R2_SECRET_ACCESS_KEY; opcional R2_BUCKET (padrão painel-dados).
Sem env ou com --sem-r2, acumula só a partir do arquivo local existente.
Nunca derruba o workflow: erro de R2 vira aviso e segue com o que tem.
"""
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from json_seguro import dump_seguro  # noqa: E402

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(RAIZ, "docs")
SAIDA = os.path.join(DOCS, "historico_resultados.json")
MODOS = ("media", "r2", "r3", "dol")


def chave(e):
    return (e.get("ativo"), e.get("cisd_iso"), e.get("mapa"))


def tem_fechamento(e):
    res = e.get("resultados") or {}
    return any((res.get(m) or {}).get("r") is not None
               and (res.get(m) or {}).get("status") != "aberta"
               for m in MODOS)


def ler_balanco():
    """Entradas do balanco atual: embutido no crt_monitor.json ou balanco.json."""
    for nome in ("crt_monitor.json", "balanco.json"):
        caminho = os.path.join(DOCS, nome)
        if not os.path.exists(caminho):
            continue
        try:
            dados = json.load(open(caminho, encoding="utf-8"))
        except Exception as exc:
            print(f"historico: {nome} ilegível ({exc})")
            continue
        bal = dados.get("balanco") if nome == "crt_monitor.json" else dados
        if bal and bal.get("entradas"):
            return bal["entradas"]
    return []


def baixar_do_r2():
    """Histórico atual do cofre; {} se não existir ou sem credenciais."""
    if "--sem-r2" in sys.argv:
        return {}
    faltam = [v for v in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID",
                          "R2_SECRET_ACCESS_KEY") if not os.environ.get(v)]
    if faltam:
        print("historico: sem secrets R2, acumulando só do local")
        return {}
    try:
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
        obj = s3.get_object(Bucket=os.environ.get("R2_BUCKET", "painel-dados"),
                            Key="historico_resultados.json")
        return json.loads(obj["Body"].read().decode("utf-8"))
    except Exception as exc:  # primeira vez (404) ou falha: começa do balanco
        print(f"historico: R2 sem histórico anterior ({type(exc).__name__})")
        return {}


def main():
    mapa = {}
    anterior = baixar_do_r2()
    for e in anterior.get("entradas") or []:
        if e.get("ativo") and e.get("cisd_iso"):
            mapa[chave(e)] = e
    if not mapa and os.path.exists(SAIDA):  # reserva local (teste/manual)
        try:
            for e in json.load(open(SAIDA, encoding="utf-8")).get("entradas") or []:
                mapa[chave(e)] = e
        except Exception:
            pass

    novas = atualizadas = 0
    for e in ler_balanco():
        if not (e.get("ativo") and e.get("cisd_iso")) or not tem_fechamento(e):
            continue
        k = chave(e)
        if k not in mapa:
            novas += 1
        elif mapa[k] != e:
            atualizadas += 1
        mapa[k] = e  # versão do balanco é a mais fresca

    entradas = sorted(mapa.values(), key=lambda e: e.get("cisd_iso") or "")
    saida = {
        "gerado": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "desde": entradas[0]["dia"] if entradas else None,
        "ate": entradas[-1]["dia"] if entradas else None,
        "entradas": entradas,
    }
    os.makedirs(DOCS, exist_ok=True)
    with open(SAIDA, "w", encoding="utf-8") as f:
        dump_seguro(saida, f, ensure_ascii=False, separators=(",", ":"))
    print(f"historico: {len(entradas)} entradas "
          f"({saida['desde']} → {saida['ate']}), "
          f"{novas} novas, {atualizadas} atualizadas")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
