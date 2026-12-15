"""Compara, no histórico guardado em monitor/dados/, a entrada no fechamento do CISD com a entrada na OTE.

Uso: python tools/comparar_ote.py [NQ ES GC ...]
Roda o mesmo scan do backtest (monitor/backtest.py) e imprime, por ativo e tempo:
quantas entradas, quantas a OTE preencheu, % que chegou ao alvo do C1 antes do stop e o resultado médio em R
com saída fixa em 2R, 3R e no alvo do C1 (o resto sai às 17:00 NY ou no stop).
É estudo, não recomendação de investimento.
"""
from __future__ import annotations

import os
import sys

import numpy as np
import pandas as pd

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RAIZ, "monitor"))
import backtest as B  # noqa: E402


def r_saida(t, alvo):
    """Resultado em R com alvo fixo: alvo se o MFE chegou lá antes do stop; senão -1 (stop) ou o fechamento do dia."""
    if t["mfe"] >= alvo:
        return alvo
    return t["fim_r"]


def linha(nome, ts):
    if not ts:
        return f"{nome:<10} 0"
    alvo_c1 = np.mean([t["alvo_ok"] for t in ts]) * 100
    m2 = np.mean([r_saida(t, 2) for t in ts])
    m3 = np.mean([r_saida(t, 3) for t in ts])
    mc1 = np.mean([t["alvo_r"] if t["alvo_ok"] else t["fim_r"] for t in ts])
    risco = np.median([t["risco"] for t in ts])
    return f"{nome:<10} {len(ts):>4}  alvo C1 {alvo_c1:5.1f}%  média R: 2R {m2:+.2f} · 3R {m3:+.2f} · C1 {mc1:+.2f}  stop mediano {risco:.1f} pts"


def main(ativos):
    for cod in ativos:
        p = os.path.join(B.DADOS, f"{cod}_5m.csv.gz")
        df = pd.read_csv(p, index_col=0)
        df.index = pd.to_datetime(df.index, utc=True)
        print(f"\n== {cod}  {B.M.hora(df.index[0])} → {B.M.hora(df.index[-1])} ==")
        for tf in B.CFG["mapas"]:
            trs, _ = B.scan(df, tf)
            trs = [t for t in trs if not t["aberta"]]
            otes = [t["ote"] for t in trs if t.get("ote") and t["ote"].get("t") and not t["ote"]["aberta"]]
            print(f"-- {tf}: {len(trs)} entradas CISD, OTE preencheu {len(otes)}")
            print("  " + linha("CISD", trs))
            print("  " + linha("OTE 70,5%", otes))


if __name__ == "__main__":
    main(sys.argv[1:] or ["NQ", "ES"])
