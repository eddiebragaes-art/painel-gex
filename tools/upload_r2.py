#!/usr/bin/env python3
"""Sobe docs/*.json para o bucket R2 privado (painel-dados).

Env obrigatórias (secrets do GitHub Actions, nunca no código):
  R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY
Env opcional: R2_BUCKET (padrão painel-dados), DOCS_DIR (padrão docs)
Uso: python tools/upload_r2.py [arquivo.json ...]   (sem args: todos docs/*.json)
"""
import glob
import json
import os
import sys

import boto3
from botocore.config import Config

PERMITIDOS = {
    "data.json", "crt_monitor.json", "checklist.json", "balanco.json",
    "backtest.json", "analises.json", "journal.json", "candles.json",
    "niveis_dia.json", "history.json", "validacao_zonas.json", "historico_resultados.json",
}


def main() -> int:
    faltam = [v for v in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
              if not os.environ.get(v)]
    if faltam:
        print("Faltam secrets:", ", ".join(faltam), file=sys.stderr)
        return 2
    bucket = os.environ.get("R2_BUCKET", "painel-dados")
    docs = os.environ.get("DOCS_DIR", "docs")
    alvos = sys.argv[1:] or sorted(glob.glob(os.path.join(docs, "*.json")))
    s3 = boto3.client(
        "s3",
        endpoint_url=f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        region_name="auto",
        config=Config(retries={"max_attempts": 3}),
    )
    # Valida TODOS antes de subir qualquer um: JSON inválido (NaN/Infinity
    # do Python não é JSON para o navegador) nunca substitui o dado bom no R2.
    validos = []
    for caminho in alvos:
        nome = os.path.basename(caminho)
        if nome not in PERMITIDOS or not os.path.exists(caminho):
            print("ignorado:", caminho)
            continue
        with open(caminho, encoding="utf-8") as f:
            json.load(f, parse_constant=lambda c: (_ for _ in ()).throw(
                ValueError(f"{nome}: constante inválida {c}")))
        validos.append(caminho)
    enviados = 0
    for caminho in validos:
        nome = os.path.basename(caminho)
        s3.upload_file(caminho, bucket, nome,
                       ExtraArgs={"ContentType": "application/json",
                                  "CacheControl": "private, no-store"})
        print("subiu:", nome)
        enviados += 1
    print(f"{enviados} arquivo(s) no bucket {bucket}")
    return 0 if enviados else 1


if __name__ == "__main__":
    raise SystemExit(main())
