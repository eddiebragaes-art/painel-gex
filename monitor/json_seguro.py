"""JSON seguro para o app: NaN/Infinity do Python NÃO é JSON para o navegador.

Um único float não-finito (preço NaN de vela vazia do Yahoo, divisão por
risco zero, nível ausente) fazia json.dump emitir `NaN`/`Infinity` literal;
o navegador recusava o parse do arquivo INTEIRO e a tela caía em "não
consegui carregar" mesmo com HTTP 200. Aqui todo payload é sanitizado
(não-finito -> None) e gravado com allow_nan=False: se algo escapar, o
gerador falha alto em vez de publicar arquivo que o app rejeita.
"""
from __future__ import annotations

import json
import math


def sanitizar(obj):
    """Cópia recursiva JSON-válida: float não-finito/NaT -> None,
    tipos numpy/pandas -> tipos Python. Não altera o original."""
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): sanitizar(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitizar(v) for v in obj]
    # numpy/pandas sem importar: bool_/integer/floating têm item();
    # NaT/NA viram None pelo nome do tipo.
    if type(obj).__name__ in ("NaTType", "NAType"):
        return None
    item = getattr(obj, "item", None)
    if callable(item):
        try:
            return sanitizar(item())
        except Exception:  # noqa: BLE001
            return None
    return obj


def dump_seguro(obj, destino, **kwargs):
    """json.dump sanitizado com allow_nan=False. destino: caminho ou arquivo."""
    texto = json.dumps(sanitizar(obj), allow_nan=False, **kwargs)
    if isinstance(destino, (str, bytes)) or hasattr(destino, "__fspath__"):
        with open(destino, "w", encoding="utf-8") as f:
            f.write(texto)
    else:
        destino.write(texto)
    return texto
