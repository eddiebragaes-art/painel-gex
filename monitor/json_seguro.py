"""JSON seguro para o app: NaN/Infinity do Python NÃO é JSON para o navegador.

Um único float não-finito (preço NaN de vela vazia do Yahoo, divisão por
risco zero, nível ausente) fazia json.dump emitir `NaN`/`Infinity` literal;
o navegador recusava o parse do arquivo INTEIRO e a tela caía em "não
consegui carregar" mesmo com HTTP 200. Aqui todo payload é sanitizado
(não-finito -> None), gravado com allow_nan=False, conferido com parse
estrito estilo navegador e publicado no disco de forma ATÔMICA
(tmp + os.replace): processo morto no meio da escrita nunca deixa
arquivo truncado/vazio para o upload subir por cima do bom no R2.
"""
from __future__ import annotations

import json
import math
import os
import tempfile


def sanitizar(obj):
    """Cópia recursiva JSON-válida: float não-finito/NaT -> None,
    tipos numpy/pandas -> tipos Python, desconhecido -> str.
    Não altera o original."""
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): sanitizar(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitizar(v) for v in obj]
    if isinstance(obj, (set, frozenset)):
        return [sanitizar(v) for v in sorted(obj, key=str)]
    if isinstance(obj, (bytes, bytearray)):
        return bytes(obj).decode("utf-8", "replace")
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
    return str(obj)


def _estrito(texto):
    """Parse estilo navegador: NaN/Infinity literal é erro."""
    return json.loads(texto, parse_constant=lambda c: (_ for _ in ()).throw(
        ValueError(f"constante invalida no JSON: {c}")))


def dump_seguro(obj, destino, **kwargs):
    """json.dump sanitizado com allow_nan=False + prova estrita.
    destino caminho: escrita atômica (tmp no mesmo diretório +
    os.replace); se serializar/conferir falhar, o arquivo anterior
    fica intacto. destino arquivo aberto: escreve o texto já provado."""
    kwargs.pop("default", None)  # sanitizar já converte desconhecido p/ str
    texto = json.dumps(sanitizar(obj), allow_nan=False, **kwargs)
    _estrito(texto)
    if isinstance(destino, (str, bytes)) or hasattr(destino, "__fspath__"):
        caminho = os.fspath(destino)
        pasta = os.path.dirname(os.path.abspath(caminho))
        os.makedirs(pasta, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=pasta, prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(texto)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, caminho)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    else:
        destino.write(texto)
    return texto
