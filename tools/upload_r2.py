#!/usr/bin/env python3
"""Sobe docs/*.json para o bucket R2 privado (painel-dados).

Cada arquivo é tratado isoladamente: NaN/Infinity literal (JSON inválido
para o navegador) é sanitizado para null antes do upload; um arquivo
irrecuperável não bloqueia os demais. O corpo enviado é o JSON
resserializado estrito (allow_nan=False), nunca os bytes originais.
Env: R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY.
Uso: python tools/upload_r2.py [arquivo.json ...]
"""
import glob
import json
import math
import os
import sys


PERMITIDOS = {
    "data.json", "crt_monitor.json", "checklist.json", "balanco.json",
    "backtest.json", "analises.json", "journal.json", "candles.json",
    "niveis_dia.json", "history.json", "validacao_zonas.json", "historico_resultados.json",
}
CONSTANTES = {"NaN": float("nan"), "Infinity": float("inf"), "-Infinity": float("-inf")}


def sanitizar(obj):
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): sanitizar(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sanitizar(v) for v in obj]
    return obj


def corpo_seguro(caminho):
    with open(caminho, encoding="utf-8-sig") as f:
        dados = json.load(f, parse_constant=lambda c: CONSTANTES[c])
    texto = json.dumps(sanitizar(dados), ensure_ascii=False,
                       separators=(",", ":"), allow_nan=False)
    # prova final no padrão do navegador
    json.loads(texto, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    return texto.encode("utf-8")


def main() -> int:
    faltam = [v for v in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
              if not os.environ.get(v)]
    if faltam:
        print("Faltam secrets:", ", ".join(faltam), file=sys.stderr)
        return 2
    bucket = os.environ.get("R2_BUCKET", "painel-dados")
    docs = os.environ.get("DOCS_DIR", "docs")
    alvos = sys.argv[1:] or sorted(glob.glob(os.path.join(docs, "*.json")))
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
    enviados = falhas = 0
    for caminho in alvos:
        nome = os.path.basename(caminho)
        if nome not in PERMITIDOS or not os.path.exists(caminho):
            print("ignorado:", caminho)
            continue
        try:
            corpo = corpo_seguro(caminho)
            s3.put_object(Bucket=bucket, Key=nome, Body=corpo,
                          ContentType="application/json",
                          CacheControl="private, no-store")
        except Exception as e:  # noqa: BLE001 - um arquivo não trava os outros
            falhas += 1
            print(f"FALHOU {nome}: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        print("subiu:", nome)
        enviados += 1
    print(f"{enviados} arquivo(s) no bucket {bucket}; {falhas} falha(s)")
    return 0 if enviados and not falhas else 1


if __name__ == "__main__":
    raise SystemExit(main())
