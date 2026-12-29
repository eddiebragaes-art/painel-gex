#!/usr/bin/env python3
"""Baixa do bucket R2 privado os JSON da rodada anterior, antes de rodar um robô.

Os docs/*.json não ficam mais no repositório. Sem este passo cada rodada começa
do zero e o gex.py refaz os níveis do dia, que devem ficar fixos desde as 8:45 NY.

Usa as mesmas env do upload_r2.py.
Uso: python tools/baixar_r2.py arquivo.json [...]
Arquivo que ainda não existe no bucket não é erro (primeira vez). Qualquer outra
falha termina com código 1, para a rodada parar antes de sobrescrever dados bons.
"""
import os
import sys

from boto3.exceptions import Boto3Error
from botocore.exceptions import BotoCoreError, ClientError

from upload_r2 import PERMITIDOS, cliente, faltam_secrets


def main() -> int:
    faltam = faltam_secrets()
    if faltam:
        print("Faltam secrets:", ", ".join(faltam), file=sys.stderr)
        return 2
    alvos = sys.argv[1:]
    if not alvos:
        print("Diga quais arquivos baixar", file=sys.stderr)
        return 2
    bucket = os.environ.get("R2_BUCKET", "painel-dados")
    s3 = cliente()
    falhou = False
    for caminho in alvos:
        nome = os.path.basename(caminho)
        if nome not in PERMITIDOS:
            print("não permitido:", caminho, file=sys.stderr)
            falhou = True
            continue
        os.makedirs(os.path.dirname(caminho) or ".", exist_ok=True)
        try:
            s3.download_file(bucket, nome, caminho)
            print("baixou:", nome)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey"):
                print("ainda não existe no bucket:", nome)
            else:
                print("falhou:", nome, e, file=sys.stderr)
                falhou = True
        except (Boto3Error, BotoCoreError, OSError) as e:
            print("falhou:", nome, e, file=sys.stderr)
            falhou = True
    return 1 if falhou else 0


if __name__ == "__main__":
    raise SystemExit(main())
