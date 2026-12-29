"""CRT MONITOR do painel: mapa ativo × timeframe (Mensal · Semanal · Diário · 12H · 7H · 6H · 4H).

Porta, em Python, o indicador "TLK CRT MONITOR" (Pine) do Eddie, com a mesma lógica:
- velas de mapa montadas das velas do gráfico (relógio de NY, ciclo 18:00);
- captura C2 viva mais nova entre as últimas N velas de cada mapa (C2 varre máx/mín do C1 e fecha de volta);
- CISD da extremidade de C2 (abertura da sequência contrária, dojis ignorados, como FindCISDLevel);
  feito no 1º fechamento além do nível; nova extremidade = novo nível;
- alvo = 50% de C1 · DOL = extremo oposto de C1 (medidos depois do CISD).

Estágios: 1 aguarda CISD · 2 CISD · 3 alvo ✓ · 4 DOL ✓ · 0 sem captura · 9 sem histórico (sinal = direção).

Regras oficiais aprovadas pelo usuário em 29/12/2026 (auditoria Sidney):
1. Captura completa ANTES do CISD: o CISD só é oficial se, no fechamento
   que cruza o nível do CISD, a captura já está válida (C2 varreu o extremo
   do C1 e fechou de volta dentro do range do C1). CISD confirmado com a
   captura ainda inválida é só OBSERVAÇÃO; ele só vira oficial num cruzamento
   NOVO do nível depois de a captura validar (preço voltar para o outro lado
   do nível e fechar além dele de novo). Captura que valida no mesmo
   fechamento do cruzamento conta (captura válida naquele fechamento).
2. Entrada oficial a MERCADO no fechamento da vela do CISD oficial
   (não no nível do CISD); stop = extremo do C2 naquele momento, congelado;
   alvo 1:2/1:3 recalculado da entrada a mercado. O nível do CISD fica
   registrado (`nivel_cisd`) para auditoria.
3. Flip pós-stop só com captura NOVA + CISD novo: CISD contrário sozinho
   (mesma vela C2 da entrada stopada) não gera entrada oficial — ver a
   guarda em balanco.montar().

Dados: 5m (arquivo monitor/dados/*_5m.csv.gz + últimos 8 dias do Yahoo). Antes do arquivo de 5m,
e em buracos dele, entram velas de 1h do Yahoo (cache monitor/dados/*_1h.csv.gz), para o Mensal ter histórico.
Grava docs/crt_monitor.json (página docs/crt.html). Não é recomendação de investimento.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from json_seguro import dump_seguro  # noqa: E402

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(RAIZ, "monitor", "config.json"), encoding="utf-8"))
DADOS = os.path.join(RAIZ, "monitor", "dados")
SAIDA = os.path.join(RAIZ, "docs", "crt_monitor.json")
NY = "America/New_York"

MAPAS = ["M", "W", "D", "12H", "7H", "6H", "4H"]
NOMES = {"M": "Mensal", "W": "Semanal", "D": "Diário", "12H": "12H", "7H": "7H", "6H": "6H", "4H": "4H"}
INTRA = {"M": False, "W": False, "D": False, "12H": True, "7H": True, "6H": True, "4H": True}
VELAS = 6          # velas por mapa (igual ao Pine)
HIST_DIAS = 200    # histórico usado para montar as velas
CICLO_H = 18       # ciclo padrão NY (futuros); Forex/DXY usam 17 no config
EVENTOS_MAX = 80
REG_DIAS = 12     # dias de CISD registrados para o placar
# Registro no nascimento (auditoria Sidney 29/12/2026): captura que morre
# antes do C2 fechar NÃO pode sumir do registro. A fonte emite essas
# entradas enquanto o CISD está no pregão atual (+ margem de 2h, que cobre
# atraso do Yahoo + ciclo do robô + queda curta); uma vez adotada pelo
# ledger, a entrada nunca some (selo corrigida/invalidada). Fora da janela
# a fonte não reemite mortas antigas: nada de backfill disfarçado do
# histórico — readotação antiga só pela lista auditada abaixo.
MARGEM_REGISTRO_H = 2
# Readotação auditada (relatório do Sidney, pregão 29/12/2026): as duas
# entradas foram vistas ao vivo pela equipe (11 operações) e sumiram pelo
# filtro antigo. Chave: (ativo, dir, cisd_iso UTC). O ledger carimba selo
# de correção e origem vista_ao_vivo; primeira_vez_visto é a readotação.
READOTADAS_AUDITORIA = {
    ("GC", -1, "2026-12-29T01:45:00+00:00"),  # venda 28/12 20:45 NY, take
    ("GC", 1, "2026-12-29T13:10:00+00:00"),   # compra 29/12 08:10 NY, loss
}


# ─────────────────────────── Dados ───────────────────────────
def ler_csv(p: str) -> pd.DataFrame | None:
    if not os.path.exists(p):
        return None
    df = pd.read_csv(p, index_col=0)
    df.index = pd.to_datetime(df.index, utc=True)
    return df[["Open", "High", "Low", "Close"]].dropna()


def baixar_yahoo(tickers: list[str], period: str, interval: str) -> dict[str, pd.DataFrame]:
    import yfinance as yf
    out: dict[str, pd.DataFrame] = {}
    agora = pd.Timestamp.now(tz="UTC")
    passo = pd.Timedelta(interval.replace("m", "min").replace("h", "H").lower())
    for tk in tickers:
        try:
            r = yf.download(tk, period=period, interval=interval, prepost=True, auto_adjust=False,
                            progress=False, threads=False, multi_level_index=False)
            df = r[["Open", "High", "Low", "Close"]].dropna()
            if df.index.tz is None:
                df.index = df.index.tz_localize("UTC")
            df.index = df.index.tz_convert("UTC")
            out[tk] = df[df.index + passo <= agora]  # só velas fechadas
        except Exception as e:  # noqa: BLE001
            print("yahoo falhou:", tk, interval, e)
    return out


def montar_serie(cod: str, cfg_at: dict, novo5: pd.DataFrame | None, h1: pd.DataFrame | None) -> pd.DataFrame | None:
    """5m (arquivo + novo) e, onde não há 5m, velas de 1h."""
    partes = [x for x in (ler_csv(os.path.join(DADOS, f"{cod}_5m.csv.gz")), novo5) if x is not None and len(x)]
    m5 = pd.concat(partes) if partes else pd.DataFrame(columns=["Open", "High", "Low", "Close"])
    m5 = m5[~m5.index.duplicated(keep="last")].sort_index()
    if h1 is not None and len(h1):
        cobertas = set(m5.index.floor("h")) if len(m5) else set()
        h1 = h1[[t not in cobertas for t in h1.index]]
        if len(m5):
            h1 = h1[h1.index < m5.index[-1]]
        m5 = pd.concat([h1, m5]).sort_index()
    else:
        h1 = None
    if m5.empty:
        return None
    ini = m5.index[-1] - pd.Timedelta(days=HIST_DIAS + 30)  # +30: sequências de velas antes da janela
    m5 = m5[m5.index >= ini]
    m5.attrs["ultima_1h"] = h1.index[-1] if h1 is not None and len(h1) else None
    m5.attrs["inicio"] = m5.index[0]
    return m5


# ─────────────────────────── Motor (porta do Pine) ───────────────────────────
class Cdl:
    # ctBu/ctBe = CISD observado (1º fechamento além do nível, captura válida
    # ou não). ctBuOf/ctBeOf = CISD OFICIAL (regra 1: cruzamento novo com a
    # captura já válida); ent*Of = fechamento dessa vela (entrada a mercado,
    # regra 2); stop*Of = extremo do C2 congelado nesse momento.
    # lvBuT/lvBeT = vela do extremo atual (nova extremidade zera o oficial).
    __slots__ = ("o", "h", "l", "c", "ot", "part", "lvBu", "ctBu", "exBu", "lvBe", "ctBe", "exBe", "lvBuT", "lvBeT",
                 "ctBuOf", "entBuOf", "stopBuOf", "ctBeOf", "entBeOf", "stopBeOf")

    def __init__(self, o, h, l, c, ot, part, bear_run, bull_run):
        self.o, self.h, self.l, self.c, self.ot, self.part = o, h, l, c, ot, part
        self.lvBu, self.ctBu, self.exBu = bear_run, None, None
        self.lvBe, self.ctBe, self.exBe = bull_run, None, None
        self.lvBuT = self.lvBeT = ot
        self.ctBuOf = self.entBuOf = self.stopBuOf = None
        self.ctBeOf = self.entBeOf = self.stopBeOf = None


def track(x: Cdl, forming: bool, hi, lo, cl, t, bear_run, bull_run):
    nl = forming and lo < x.l
    nh = forming and hi > x.h
    if forming:
        x.c = cl
    if nl:
        x.l, x.lvBu, x.ctBu, x.exBu = lo, bear_run, None, None
        x.lvBuT, x.ctBuOf, x.entBuOf, x.stopBuOf = t, None, None, None
    elif x.lvBu is not None:
        if x.ctBu is None:
            if cl > x.lvBu:
                x.ctBu = t
        else:
            x.exBu = hi if x.exBu is None else max(x.exBu, hi)
    if nh:
        x.h, x.lvBe, x.ctBe, x.exBe = hi, bull_run, None, None
        x.lvBeT, x.ctBeOf, x.entBeOf, x.stopBeOf = t, None, None, None
    elif x.lvBe is not None:
        if x.ctBe is None:
            if cl < x.lvBe:
                x.ctBe = t
        else:
            x.exBe = lo if x.exBe is None else min(x.exBe, lo)


def chaves(idx: pd.DatetimeIndex, ciclo_h: int = CICLO_H) -> dict[str, np.ndarray]:
    t = idx.tz_convert(NY)
    mins = t.hour * 60 + t.minute
    cyc = (mins - ciclo_h * 60) % 1440
    dia_neg = (t - pd.Timedelta(hours=ciclo_h) + pd.Timedelta(days=1)).normalize()  # data do pregão
    d0 = np.asarray((dia_neg.tz_localize(None) - pd.Timestamp("1970-01-01")).days, dtype=np.int64)
    cyc = np.asarray(cyc, dtype=np.int64)
    return {
        "M": np.asarray(dia_neg.year * 100 + dia_neg.month, dtype=np.int64),
        "W": d0 - np.asarray(dia_neg.day_of_week, dtype=np.int64),
        "D": d0,
        "12H": d0 * 10 + cyc // 720,
        "7H": d0 * 10 + np.minimum(3, cyc // 420),
        "6H": d0 * 10 + cyc // 360,
        "4H": d0 * 10 + cyc // 240,
    }


def estado(a: list[Cdl], pr=None):
    """Versão leve do ler_mapa para o registro: (dir, C2.ot, C1.ot, ct, estágio) ou None.
    Usa a mesma captura principal da exibição (_principal): assim o placar
    continua contando a captura com CISD (alvo/DOL dela) mesmo quando a vela
    seguinte varre o extremo oposto, sem duplicar nem fazer a linha sumir."""
    n = len(a)
    if n < 2 or a[1].part:
        return None
    if pr is None:
        pr = _principal(a)
    if pr is None:
        return None
    i, d = pr
    c2, c1 = a[i], a[i + 1]
    ct = c2.ctBu if d > 0 else c2.ctBe
    if ct is None:
        return None
    ex = c2.exBu if d > 0 else c2.exBe
    eq, dol = (c1.h + c1.l) / 2, (c1.h if d > 0 else c1.l)
    st = 2
    if ex is not None:
        st = 4 if (ex >= dol if d > 0 else ex <= dol) else 3 if (ex >= eq if d > 0 else ex <= eq) else 2
    # níveis para o Balanço do dia: nivel_cisd = nível do CISD (auditoria);
    # entrada oficial = fechamento da vela do CISD oficial (regra 2), stop =
    # extremo do C2 congelado nesse fechamento. Sem CISD oficial (regra 1),
    # é observação: entrada/stop de referência = nível/extremo atuais.
    nivel = c2.lvBu if d > 0 else c2.lvBe
    ct_of = c2.ctBuOf if d > 0 else c2.ctBeOf
    oficial = ct_of is not None
    entrada = (c2.entBuOf if d > 0 else c2.entBeOf) if oficial else nivel
    stop = (c2.stopBuOf if d > 0 else c2.stopBeOf) if oficial else (c2.l if d > 0 else c2.h)
    return d, c2.ot, c1.ot, ct, st, i, entrada, stop, dol, oficial, ct_of, nivel


def rodar_motor(df: pd.DataFrame, reg_desde: pd.Timestamp | None = None, reg: dict | None = None, ciclo_h: int = CICLO_H) -> dict[str, list[Cdl]]:
    o, h, l, c = (df[k].to_numpy(dtype=float) for k in ("Open", "High", "Low", "Close"))
    ts = df.index
    ks = chaves(ts, ciclo_h)
    inicio = ts[-1] - pd.Timedelta(days=HIST_DIAS)
    i0 = int(ts.searchsorted(inicio))
    maps = {m: [] for m in MAPAS}
    mk = {m: None for m in MAPAS}
    bear_run = bull_run = None
    last_att = 0
    prev_cl = None  # fechamento da vela anterior (cruzamento novo do CISD, regra 1)
    for i in range(len(df)):
        att = 1 if c[i] > o[i] else -1 if c[i] < o[i] else 0
        if att == -1 and last_att != -1:
            bear_run = o[i]
        if att == 1 and last_att != 1:
            bull_run = o[i]
        if att != 0:
            last_att = att
        if i < i0:
            prev_cl = c[i]
            continue
        hi, lo, cl, t = h[i], l[i], c[i], ts[i]
        for m in MAPAS:
            arr, key = maps[m], ks[m][i]
            if key != mk[m] or not arr:
                for x in arr:
                    track(x, False, hi, lo, cl, t, bear_run, bull_run)
                arr.insert(0, Cdl(o[i], hi, lo, cl, t, len(arr) == 0, bear_run, bull_run))
                del arr[VELAS:]
                mk[m] = key
            else:
                for j, x in enumerate(arr):
                    track(x, j == 0, hi, lo, cl, t, bear_run, bull_run)
        # CISD OFICIAL (regra 1): cruzamento NOVO do nível do CISD num
        # fechamento em que a captura já está válida (candidata viva do
        # mapa). CISD confirmado antes da captura validar não oficializa
        # retroativamente quando ela valida depois (casos YM 04:20 e
        # NQ 07:10 de 29/12): fica observação até um cruzamento novo.
        # A vela do extremo não oficializa (mesma regra do CISD observado:
        # nova extremidade zera a confirmação naquela vela).
        for m in MAPAS:
            for idx, d in _candidatos(maps[m]):
                x = maps[m][idx]
                if d > 0:
                    if x.ctBuOf is None and x.lvBu is not None and x.lvBuT is not None \
                            and x.lvBuT < t and cl > x.lvBu \
                            and (prev_cl is None or prev_cl <= x.lvBu):
                        x.ctBuOf, x.entBuOf, x.stopBuOf = t, cl, x.l
                else:
                    if x.ctBeOf is None and x.lvBe is not None and x.lvBeT is not None \
                            and x.lvBeT < t and cl < x.lvBe \
                            and (prev_cl is None or prev_cl >= x.lvBe):
                        x.ctBeOf, x.entBeOf, x.stopBeOf = t, cl, x.h
        prev_cl = cl
        # registro de cada CISD (captura viva mais nova do mapa) e de quando tocou alvo / DOL
        if reg is not None and t >= reg_desde:
            for m in MAPAS:
                # Registra TODA captura com CISD, não só a principal da
                # exibição: venda confirmada após compra stopada (sem DOL)
                # não pode sumir do Balanço por regra de exibição.
                for pr in _candidatos(maps[m]):
                  e = estado(maps[m], pr)
                  if e is None:
                      continue
                  d, c2t, c1t, ct, st, i_c2, entrada, stop, dol, oficial, ct_of, nivel = e
                  # uma linha por captura (mapa, lado, vela C2); se o C2 fez nova extremidade, vale o CISD novo
                  k = (m, d, c2t)
                  r = reg.get(k)
                  if r is None or r["cisd"] != ct:
                      r = reg[k] = {"mapa": m, "dir": d, "c2": c2t, "c1": c1t, "cisd": ct, "alvo": None, "dol": None,
                                    "fechada": False, "entrada": entrada, "stop": stop, "dol_nivel": dol,
                                    # captura válida no fechamento do CISD observado?
                                    # (só é True se o registro nasceu na própria vela do CISD)
                                    "captura_valida_no_cisd_obs": ct == t}
                  r["entrada"], r["stop"], r["dol_nivel"] = entrada, stop, dol
                  r["oficial"] = oficial
                  r["observacao"] = not oficial
                  r["motivo_observacao"] = None if oficial else "cisd_antes_da_captura"
                  r["cisd_oficial"] = ct_of
                  r["nivel_cisd"] = nivel
                  if i_c2 > 0:
                      r["fechada"] = True  # C2 fechou e a captura continuou valendo
                  r["ultima"] = t
                  if st >= 3 and r["alvo"] is None:
                      r["alvo"] = t
                  if st >= 4 and r["dol"] is None:
                      r["dol"] = t
    return maps


def ny(t: pd.Timestamp, fmt: str) -> str:
    return t.tz_convert(NY).strftime(fmt)


def rotulo(t: pd.Timestamp, m: str, ciclo_h: int = CICLO_H) -> str:
    """Nome curto da vela: intradiário = hora de abertura (09h), D/W = data (15/12), M = mês (11/2026)."""
    if INTRA[m]:
        return t.tz_convert(NY).floor("h").strftime("%Hh")
    if m == "M":
        return (t.tz_convert(NY) + pd.Timedelta(hours=24 - ciclo_h)).strftime("%m/%Y")
    return (t.tz_convert(NY) + pd.Timedelta(hours=24 - ciclo_h)).strftime("%d/%m")


def _candidatos(a: list[Cdl]) -> list[tuple[int, int]]:
    """Capturas vivas do mapa (índice da C2, direção), da mais nova para a mais velha."""
    out = []
    for i in range(len(a) - 1):
        c2, c1 = a[i], a[i + 1]
        if c1.part or c2.part:
            continue
        be = c2.h > c1.h and c2.c < c1.h
        bu = c2.l < c1.l and c2.c > c1.l
        for k in range(i):
            be = be and a[k].h <= c2.h
            bu = bu and a[k].l >= c2.l
        if be or bu:
            out.append((i, 1 if (bu and not be) else -1 if (be and not bu) else (1 if c2.c >= c2.o else -1)))
    return out


def _principal(a: list[Cdl]) -> tuple[int, int] | None:
    """Captura principal exibida no mapa. Mesma regra do motor do checklist:
    a vela seguinte (C3/expansão) de uma captura com CISD não a substitui só
    por varrer o extremo oposto; a contrária só assume se a anterior já
    entregou o DOL e ela tem CISD próprio, ou se a anterior foi invalidada
    (saiu dos candidatos vivos). O registro do placar usa a mesma principal
    (estado), para a linha da captura não sumir nem duplicar."""
    cands = _candidatos(a)
    if not cands:
        return None

    def cisd(i, d):
        return a[i].ctBu if d > 0 else a[i].ctBe

    def dol_ok(i, d):
        q2, q1 = a[i], a[i + 1]
        ex = q2.exBu if d > 0 else q2.exBe
        dol = q1.h if d > 0 else q1.l
        return cisd(i, d) is not None and ex is not None and (ex >= dol if d > 0 else ex <= dol)

    pi, pd_ = cands[0]
    for i, d in cands[1:]:
        if d == pd_:
            continue
        if pi == i - 1 and cisd(i, d) is not None and not (dol_ok(i, d) and cisd(pi, pd_) is not None):
            pi, pd_ = i, d
    return pi, pd_


def ler_mapa(a: list[Cdl], m: str, preco: float, ciclo_h: int = CICLO_H, pr=None) -> dict:
    n = len(a)
    if n < 2 or a[1].part:
        return {"cod": 9}
    if pr is None:
        pr = _principal(a)
    if pr is None:
        return {"cod": 0}
    ix, direcao = pr
    q2, q1 = a[ix], a[ix + 1]
    bu = direcao > 0
    eq = (q1.h + q1.l) / 2
    dol = q1.h if bu else q1.l
    ct = q2.ctBu if bu else q2.ctBe
    ct_of = q2.ctBuOf if bu else q2.ctBeOf
    ex = q2.exBu if bu else q2.exBe
    lv = q2.lvBu if bu else q2.lvBe
    h_eq = ct is not None and ex is not None and (ex >= eq if bu else ex <= eq)
    h_dl = ct is not None and ex is not None and (ex >= dol if bu else ex <= dol)
    st = 1 if ct is None else 4 if h_dl else 3 if h_eq else 2
    fmt = "%d/%m %H:%M" if INTRA[m] else "%d/%m"
    stop = q2.l if bu else q2.h
    return {
        "cod": (1 if bu else -1) * st,
        "fase": f"C{ix + 2}",
        "c2_t": ny(q2.ot, fmt), "c1_t": ny(q1.ot, fmt),
        "c2_lbl": rotulo(q2.ot, m, ciclo_h), "c1_lbl": rotulo(q1.ot, m, ciclo_h),
        "c1_h": q1.h, "c1_l": q1.l,
        "c2_ext": stop,
        "cisd_nivel": lv, "cisd_t": ny(ct, "%d/%m %H:%M") if ct is not None else None,
        # regra 1: CISD oficial (captura válida no cruzamento) × observação
        "cisd_oficial": ct_of is not None,
        "cisd_oficial_t": ny(ct_of, "%d/%m %H:%M") if ct_of is not None else None,
        "entrada_oficial": (q2.entBuOf if bu else q2.entBeOf) if ct_of is not None else None,
        "alvo": eq, "dol": dol,
        "alvo_ok": h_eq, "dol_ok": h_dl,
        "ext_pos": ex,
        "vela_t": ny(a[0].ot, fmt),
        # velas do mapa, da mais velha para a atual: [o, h, l, c, rótulo, papel]
        "velas": [[x.o, x.h, x.l, x.c, rotulo(x.ot, m, ciclo_h), "C1" if k == ix + 1 else f"C{ix + 1 - k + 1}" if k <= ix else ""]
                  for k, x in reversed(list(enumerate(a)))],
        "cisd_vela": None if ct is None else next((n - 1 - k for k in range(n) if a[k].ot <= ct), None),
    }


def arred(v, casas=4):
    if isinstance(v, list):
        return [arred(x, casas) for x in v]
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, (float, np.floating)):
        f = float(v)
        return round(f, casas) if np.isfinite(f) else None
    return v


def dia_pregao(t: pd.Timestamp, ciclo_h: int = CICLO_H) -> str:
    return (t.tz_convert(NY) - pd.Timedelta(hours=ciclo_h) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")


def incluir_registro(ativo: str, r: dict, ultima_vela: pd.Timestamp,
                     ciclo_h: int = CICLO_H) -> tuple[bool, bool, bool]:
    """Decide se um registro do motor entra na fonte (placar/Balanço/ledger).

    Retorna (incluir, captura_morta_antes_c2, readotada_auditoria).
    - Captura com C2 fechada ou ainda viva na última vela: entra (regra antiga).
    - Captura morta antes do C2 fechar: entra se o CISD nasceu no pregão
      atual (+ margem), para o ledger adotar no nascimento mesmo com atraso
      de dados/queda curta — nunca some depois de adotada.
    - Readotada da lista auditada: entra sempre (dentro da janela REG_DIAS).
    - Morta antiga fora da janela: não entra (sem backfill do histórico).
    Vale para oficial e observação (regra 1): observação também nasce no
    registro e nunca some em silêncio; quem a separa do oficial é o
    balanco (lista `observacoes`), não este filtro.
    """
    morta = not r["fechada"] and r["ultima"] != ultima_vela
    readotada = (ativo, r["dir"], r["cisd"].isoformat()) in READOTADAS_AUDITORIA
    if not morta or readotada:
        return True, morta, readotada
    ny_ult = ultima_vela.tz_convert(NY)
    ini_pregao = (ny_ult - pd.Timedelta(hours=ciclo_h)).normalize() + pd.Timedelta(hours=ciclo_h)
    janela_desde = ini_pregao - pd.Timedelta(hours=MARGEM_REGISTRO_H)
    return r["cisd"] >= janela_desde.tz_convert("UTC"), morta, readotada


def placar(registros: list[dict], dias: int = 10) -> dict:
    """Placar só de CISD oficial (regra 1); observação não conta."""
    por_dia: dict[str, dict] = {}
    for r in registros:
        if not r.get("oficial", True):
            continue
        d = por_dia.setdefault(r["dia"], {"dia": r["dia"], "cisd": 0, "alvo": 0, "dol": 0,
                                          "mapas": {m: [0, 0, 0] for m in MAPAS}, "ativos": {}})
        d["cisd"] += 1
        d["alvo"] += r["alvo_t"] is not None
        d["dol"] += r["dol_t"] is not None
        pm = d["mapas"][r["mapa"]]
        pm[0] += 1
        pm[1] += r["alvo_t"] is not None
        pm[2] += r["dol_t"] is not None
        pa = d["ativos"].setdefault(r["ativo"], [0, 0, 0])
        pa[0] += 1
        pa[1] += r["alvo_t"] is not None
        pa[2] += r["dol_t"] is not None
    lista = sorted(por_dia.values(), key=lambda x: x["dia"], reverse=True)[:dias]
    return {"dias": lista}


# ─────────────────────────── Execução ───────────────────────────
EV_TXT = {1: "nova captura C2", 2: "CISD", 3: "alvo ✓ (50% C1)", 4: "DOL ✓"}


def main(offline: bool = False):
    ativos = CFG["ativos"]
    novo5: dict[str, pd.DataFrame] = {}
    h1: dict[str, pd.DataFrame] = {}
    if not offline:
        novo5 = baixar_yahoo([a["yahoo"] for a in ativos.values()], "8d", "5m")
    for cod, a in ativos.items():
        p1 = os.path.join(DADOS, f"{cod}_1h.csv.gz")
        h = ler_csv(p1)
        velho = h is None or (pd.Timestamp.now(tz="UTC") - h.index[-1]) > pd.Timedelta(days=2)
        if velho and not offline:
            got = baixar_yahoo([a["yahoo"]], "300d", "1h").get(a["yahoo"])
            if got is not None and len(got):
                h = pd.concat([h, got]) if h is not None else got
                h = h[~h.index.duplicated(keep="last")].sort_index()
                h = h[h.index >= h.index[-1] - pd.Timedelta(days=400)]
                h.round(4).to_csv(p1, compression="gzip")
        h1[cod] = h

    anterior = {}
    eventos = []
    balanco_anterior = None
    if os.path.exists(SAIDA):
        try:
            velho = json.load(open(SAIDA, encoding="utf-8"))
            anterior = {(x["cod"], m): x["mapas"].get(m, {}).get("cod") for x in velho.get("ativos", []) for m in MAPAS}
            eventos = velho.get("eventos", [])
            balanco_anterior = velho.get("balanco")
        except Exception:  # noqa: BLE001
            pass

    agora = datetime.now(timezone.utc)
    saida = {"gerado": agora.isoformat(timespec="seconds"), "mapas": MAPAS, "nomes": NOMES,
             "velas_por_mapa": VELAS, "ciclo_ny": "18:00 futuros · 17:00 Forex/DXY", "cisd_tf": "5m", "ativos": []}
    novos_ev = []
    registros: list[dict] = []
    series_principais: dict[str, pd.DataFrame] = {}
    for cod, a in ativos.items():
        df = montar_serie(cod, a, novo5.get(a["yahoo"]), h1.get(cod))
        if df is None or len(df) < 50:
            saida["ativos"].append({"cod": cod, "nome": a["nome"], "erro": "sem dados", "mapas": {}})
            continue
        ciclo = int(a.get("ciclo_ny", CICLO_H))
        reg: dict = {}
        if cod in ("GC", "NQ", "YM"):
            series_principais[cod] = df
        maps = rodar_motor(df, df.index[-1] - pd.Timedelta(days=REG_DIAS), reg, ciclo)
        for r in reg.values():
            # Registro no nascimento: captura morta antes do C2 fechar entra
            # na janela do pregão atual (+ margem) e na lista auditada; o
            # ledger adota e nunca apaga (selo corrigida). Ver incluir_registro.
            incluir, morta, readotada = incluir_registro(cod, r, df.index[-1], ciclo)
            if not incluir:
                continue
            # Regras 1+2: oficial usa o CISD oficial (cruzamento com captura
            # válida) e entrada a mercado no fechamento dele; observação usa
            # o CISD observado e fica fora do oficial (balanco.observacoes).
            cisd_uso = r["cisd_oficial"] if r.get("oficial") else r["cisd"]
            registros.append({"ativo": cod, "mapa": r["mapa"], "dir": r["dir"], "dia": dia_pregao(cisd_uso, ciclo),
                              "c2_lbl": rotulo(r["c2"], r["mapa"], ciclo), "c1_lbl": rotulo(r["c1"], r["mapa"], ciclo),
                              "c2_iso": r["c2"].isoformat(), "c1_iso": r["c1"].isoformat(),
                              "cisd_t": ny(cisd_uso, "%d/%m %H:%M"), "cisd_iso": cisd_uso.isoformat(),
                              "cisd_obs_iso": r["cisd"].isoformat(),
                              "oficial": bool(r.get("oficial")), "observacao": not r.get("oficial"),
                              "motivo_observacao": r.get("motivo_observacao"),
                              "captura_valida_no_cisd_obs": bool(r.get("captura_valida_no_cisd_obs")),
                              "nivel_cisd": r.get("nivel_cisd"),
                              "alvo_t": ny(r["alvo"], "%d/%m %H:%M") if r["alvo"] is not None else None,
                              "dol_t": ny(r["dol"], "%d/%m %H:%M") if r["dol"] is not None else None,
                              "entrada": r.get("entrada"), "stop": r.get("stop"),
                              "dol": r.get("dol_nivel"), "smt": None,
                              "captura_morta_antes_c2": morta,
                              "readotada_auditoria": readotada})
        preco = float(df["Close"].iloc[-1])
        linha = {"cod": cod, "nome": a["nome"], "preco": round(preco, int(a.get("decimais", 4))), "ciclo_ny": ciclo, "decimais": int(a.get("decimais", 2)), "ultima_vela": ny(df.index[-1], "%d/%m %H:%M"),
                 "cisd_1h_ate": None, "mapas": {}}
        if df.attrs.get("ultima_1h") is not None:
            linha["cisd_1h_ate"] = ny(df.attrs["ultima_1h"], "%d/%m/%Y")
        linha["dados_desde"] = ny(df.attrs["inicio"], "%d/%m/%Y")
        nb = ns = 0
        for m in MAPAS:
            r = {k: arred(v, max(4, int(a.get("decimais", 2)))) for k, v in ler_mapa(maps[m], m, preco, ciclo).items()}
            linha["mapas"][m] = r
            cd = r["cod"]
            if 1 <= abs(cd) <= 3:
                nb += cd > 0
                ns += cd < 0
            pv = anterior.get((cod, m))
            if pv is not None and cd != pv and cd not in (0, 9) and abs(cd) in EV_TXT:
                novos_ev.append({"t": agora.isoformat(timespec="seconds"), "ativo": cod, "mapa": m,
                                 "dir": 1 if cd > 0 else -1, "ev": EV_TXT[abs(cd)], "preco": round(preco, int(a.get("decimais", 4)))})
        linha["vies"] = {"compra": int(nb), "venda": int(ns)}
        saida["ativos"].append(linha)
    saida["eventos"] = (novos_ev[::-1] + eventos)[:EVENTOS_MAX]
    saida["placar"] = placar(registros)
    hoje = saida["placar"]["dias"][0]["dia"] if saida["placar"]["dias"] else None
    saida["placar"]["hoje"] = sorted([r for r in registros if r["dia"] == hoje and r.get("oficial", True)],
                                     key=lambda r: r["cisd_iso"], reverse=True)
    saida["observacoes"] = sorted([r for r in registros if not r.get("oficial", True)],
                                  key=lambda r: r["cisd_iso"], reverse=True)
    # Balanço do dia (interno): entradas mecânicas GC/NQ/YM 7H+4H.
    # Vai embutido em crt_monitor.json (campo "balanco", commitado a cada ciclo
    # pelo robô) e também em docs/balanco.json como reserva.
    try:
        import balanco as B
        hoje_pregao = dia_pregao(pd.Timestamp(agora))
        bal = B.montar(registros, series_principais, saida["gerado"], hoje_pregao)
        saida["balanco"] = bal
        dump_seguro(bal, os.path.join(RAIZ, "docs", "balanco.json"),
                  ensure_ascii=False, separators=(",", ":"))
        print(f"balanco: {len(bal['entradas'])} entradas desde {bal['desde']}")
    except Exception as e:  # noqa: BLE001
        print("balanco falhou:", e)
        if balanco_anterior:
            saida["balanco"] = balanco_anterior
    dump_seguro(saida, SAIDA, ensure_ascii=False, separators=(",", ":"))
    print(f"crt_monitor: {len(saida['ativos'])} ativos, {len(novos_ev)} eventos novos")

    if novos_ev and not offline:
        try:
            import rodar as R
            txt = "\n".join(f"{'▲' if e['dir'] > 0 else '▼'} <b>{e['ativo']} {NOMES[e['mapa']]}</b> · {e['ev']} · {e['preco']}"
                            for e in novos_ev if e["mapa"] in ("M", "W", "D", "12H", "7H"))
            if txt:
                R.telegram("◆ CRT MONITOR\n" + txt + "\n<i>Estudo, não recomendação.</i>")
        except Exception as e:  # noqa: BLE001
            print("telegram:", e)


if __name__ == "__main__":
    main(offline="--offline" in sys.argv)
