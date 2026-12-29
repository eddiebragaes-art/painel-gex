#!/usr/bin/env python3
"""Sobe docs/*.json para o bucket R2 privado (painel-dados).

Cada arquivo é tratado isoladamente: NaN/Infinity literal (JSON inválido
para o navegador) é sanitizado para null antes do upload; um arquivo
irrecuperável não bloqueia os demais. O corpo enviado é o JSON
resserializado estrito (allow_nan=False), nunca os bytes originais.
Env: R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY.
Uso: python tools/upload_r2.py [--seed-list] [arquivo.json ...]

--seed-list é só para analises.json/journal.json: cria o objeto no R2
com uma lista válida (a local, ou [] se ela faltar/estiver inválida)
apenas se ele ainda não existir. Nunca sobrescreve o que o workflow
do journal já publicou — o robô pode chamar em todo ciclo sem apagar
análises/operações. Sem argumentos, esses dois arquivos também são
tratados como seed (o upload genérico não pode apagar a lista viva).
"""
import glob
import json
import math
import os
import sys
from datetime import datetime, timezone


PERMITIDOS = {
    "data.json", "crt_monitor.json", "checklist.json", "balanco.json",
    "backtest.json", "analises.json", "journal.json", "candles.json",
    "niveis_dia.json", "history.json", "validacao_zonas.json", "historico_resultados.json",
}
CONSTANTES = {"NaN": float("nan"), "Infinity": float("inf"), "-Infinity": float("-inf")}
# Formato mínimo que a tela exige por arquivo (mesma régua do auth-gate):
# subir objeto sem isso derruba a Visão/Resultados mesmo com HTTP 200.
FORMATO = {"checklist.json": "ativos", "crt_monitor.json": "ativos",
           "balanco.json": "entradas", "historico_resultados.json": "entradas"}
# Upload genérico (sem args, ex. publicar.yml) varre docs/*.json do
# checkout: checklist commitado velho NÃO pode sobrescrever o fresco
# que o robô acabou de subir. Explícito do robô não passa por aqui.
FRESCOR_MAX_MIN = 30
# Listas vivas publicadas pelo workflow do journal (issues). O repo guarda
# só o seed ([]); o conteúdo real mora no R2. Seed nunca sobrescreve.
LISTAS_SEED = {"analises.json", "journal.json"}


def sanitizar(obj):
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): sanitizar(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sanitizar(v) for v in obj]
    return obj


def validar_formato(nome, dados):
    """Levanta ValueError se o payload não serve para a tela.
    Arquivo truncado/vazio já falha no json.load; aqui cai o JSON
    válido mas sem os campos (ex.: {} ou lista no lugar do objeto)."""
    campo = FORMATO.get(nome)
    if campo:
        if not isinstance(dados, dict) or not isinstance(dados.get(campo), list):
            raise ValueError(f"{nome}: formato invalido, esperava objeto com '{campo}' lista")
    elif nome in LISTAS_SEED and not isinstance(dados, list):
        raise ValueError(f"{nome}: formato invalido, esperava lista")


def _idade_min(dados):
    gerado = dados.get("gerado") if isinstance(dados, dict) else None
    if not gerado:
        return None
    try:
        t = datetime.fromisoformat(str(gerado).replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - t).total_seconds() / 60


def corpo_seguro(caminho, exigir_fresco=False):
    nome = os.path.basename(caminho)
    with open(caminho, encoding="utf-8-sig") as f:
        bruto = f.read()
    if not bruto.strip():
        raise ValueError(f"{nome}: arquivo vazio, nao sobe por cima do bom")
    dados = json.loads(bruto, parse_constant=lambda c: CONSTANTES[c])
    dados = sanitizar(dados)
    validar_formato(nome, dados)
    if exigir_fresco and nome in FORMATO:
        idade = _idade_min(dados)
        if idade is None or idade > FRESCOR_MAX_MIN:
            raise ValueError(f"{nome}: velho ({idade} min), upload generico nao sobrescreve o fresco")
    texto = json.dumps(dados, ensure_ascii=False,
                       separators=(",", ":"), allow_nan=False)
    # prova final no padrão do navegador
    json.loads(texto, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    return texto.encode("utf-8")


def corpo_lista_seed(caminho):
    """Lista local válida sanitizada; faltando/inválida/não-lista vira []."""
    try:
        with open(caminho, encoding="utf-8-sig") as f:
            dados = json.load(f, parse_constant=lambda c: CONSTANTES[c])
    except Exception:  # noqa: BLE001 - seed nasce vazio, nunca quebra o ciclo
        dados = []
    if not isinstance(dados, list):
        dados = []
    texto = json.dumps(sanitizar(dados), ensure_ascii=False,
                       separators=(",", ":"), allow_nan=False)
    json.loads(texto, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    return texto.encode("utf-8")


def _codigo_erro(e):
    resp = getattr(e, "response", None) or {}
    return str((resp.get("Error") or {}).get("Code") or
               (resp.get("ResponseMetadata") or {}).get("HTTPStatusCode") or "")


def enviar(s3, bucket, caminho, seed=False, exigir_fresco=False):
    """Retorna 'subiu', 'ja_existe' ou 'ignorado'. Levanta em falha real."""
    nome = os.path.basename(caminho)
    if nome not in PERMITIDOS:
        print("ignorado:", caminho)
        return "ignorado"
    if seed:
        if nome not in LISTAS_SEED:
            print("ignorado (seed só p/ analises/journal):", caminho)
            return "ignorado"
        try:
            s3.head_object(Bucket=bucket, Key=nome)
            print("já existe, seed não sobrescreve:", nome)
            return "ja_existe"
        except Exception as e:  # noqa: BLE001
            if _codigo_erro(e) not in ("404", "NoSuchKey", "NotFound"):
                raise
        try:
            # IfNoneMatch fecha a corrida com o workflow do journal:
            # se ele publicar entre o head e o put, o seed perde e não apaga.
            s3.put_object(Bucket=bucket, Key=nome,
                          Body=corpo_lista_seed(caminho),
                          ContentType="application/json",
                          CacheControl="private, no-store",
                          IfNoneMatch="*")
        except Exception as e:  # noqa: BLE001
            if _codigo_erro(e) in ("PreconditionFailed", "ConditionalRequestConflict", "412"):
                print("já existe, seed não sobrescreve:", nome)
                return "ja_existe"
            raise
        print("subiu seed:", nome)
        return "subiu"
    if not os.path.exists(caminho):
        print("ignorado:", caminho)
        return "ignorado"
    try:
        corpo = corpo_seguro(caminho, exigir_fresco=exigir_fresco)
    except ValueError as e:
        if exigir_fresco and "velho" in str(e):
            print("ignorado (velho, generico nao sobrescreve):", nome)
            return "ignorado"
        raise  # inválido/truncado/formato: falha visível, R2 bom fica
    s3.put_object(Bucket=bucket, Key=nome, Body=corpo,
                  ContentType="application/json",
                  CacheControl="private, no-store")
    print("subiu:", nome)
    return "subiu"


def main() -> int:
    faltam = [v for v in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
              if not os.environ.get(v)]
    if faltam:
        print("Faltam secrets:", ", ".join(faltam), file=sys.stderr)
        return 2
    bucket = os.environ.get("R2_BUCKET", "painel-dados")
    docs = os.environ.get("DOCS_DIR", "docs")
    args = [a for a in sys.argv[1:] if a != "--seed-list"]
    seed_todos = "--seed-list" in sys.argv[1:]
    explicitos = bool(args)
    alvos = args or sorted(glob.glob(os.path.join(docs, "*.json")))
    if not explicitos:
        # Upload genérico também semeia as listas, mesmo se o arquivo
        # local sumiu do checkout.
        presentes = {os.path.basename(a) for a in alvos}
        alvos += [os.path.join(docs, n) for n in sorted(LISTAS_SEED - presentes)]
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
    enviados = existentes = falhas = 0
    for caminho in alvos:
        nome = os.path.basename(caminho)
        # Explícito sem --seed-list sobrescreve (journal publicando);
        # genérico ou --seed-list nunca apaga a lista viva.
        seed = seed_todos or (not explicitos and nome in LISTAS_SEED)
        try:
            resultado = enviar(s3, bucket, caminho, seed=seed,
                               exigir_fresco=not explicitos)
        except Exception as e:  # noqa: BLE001 - um arquivo não trava os outros
            falhas += 1
            print(f"FALHOU {nome}: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        if resultado == "subiu":
            enviados += 1
        elif resultado == "ja_existe":
            existentes += 1
    print(f"{enviados} arquivo(s) no bucket {bucket}; "
          f"{existentes} já existia(m); {falhas} falha(s)")
    return 0 if (enviados or existentes) and not falhas else 1


if __name__ == "__main__":
    raise SystemExit(main())
