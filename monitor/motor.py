"""Motor do checklist GEX + CRT + Zona Key.

Reproduz, em Python, as regras dos indicadores do Eddie:
- CRT Simplificado v8 (C:\\Agentes\\CRT): velas HTF montadas das velas do gráfico,
  captura C2 (CapDir), nível e confirmação do CISD (FindCISDLevel de @athenav135), alvo = extremo oposto do C1.
- Volume Key v1.4 (C:\\trading\\zonas de reacao\\volumekey): Zona Key (pivô + bloco + FVG, varredura do 1H).
- GEX: primeiro toque do dia na Call Wall / Put Wall (níveis fixos das 8:45 NY).

Tudo roda sobre velas FECHADAS do tempo gráfico (padrão 5m). Horários em Nova York.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import time as dtime

import numpy as np
import pandas as pd

NY = "America/New_York"


# ─────────────────────────── Velas HTF (relógio de NY, ciclo 18:00) ───────────────────────────
def htf_keys(idx: pd.DatetimeIndex, sec: int, cyc_h: int = 18) -> np.ndarray:
    """Chave da vela HTF de cada vela do gráfico (igual ao nyKey do Volume Key)."""
    t = idx.tz_convert(NY)
    mins = t.hour * 60 + t.minute
    cyc_m = (mins - cyc_h * 60) % 1440
    day = (t - pd.Timedelta(hours=cyc_h)).normalize().asi8 // 86_400_000_000_000
    if sec >= 86400:
        b = np.zeros(len(t), dtype=np.int64)
    elif sec == 25200:  # 7H: 18:00 · 01:00 · 08:00 · 15:00
        b = np.minimum(3, cyc_m // 420)
    else:
        b = (cyc_m * 60) // sec
    return np.asarray(day, dtype=np.int64) * 10_000 + np.asarray(b, dtype=np.int64)


@dataclass
class HBar:
    o: float
    h: float
    l: float
    c: float
    t: pd.Timestamp
    oi: int  # índice da 1ª vela do gráfico
    ci: int  # índice da última vela do gráfico
    hi: int  # índice da máxima
    li: int  # índice da mínima
    ph: float = np.nan  # máxima / mínima do par SMT
    pl: float = np.nan


def build_htf(df: pd.DataFrame, sec: int, n: int = 6, pair: pd.DataFrame | None = None, cyc_h: int = 18) -> list[HBar]:
    """Últimas n velas HTF, da mais nova (0 = em formação) para a mais velha."""
    keys = htf_keys(df.index, sec, cyc_h)
    o, h, l, c = (df[k].to_numpy() for k in ("Open", "High", "Low", "Close"))
    ph = pl = None
    if pair is not None:
        pr = pair.reindex(df.index)
        ph, pl = pr["High"].to_numpy(), pr["Low"].to_numpy()
    bars: list[HBar] = []
    start = 0
    for i in range(1, len(df) + 1):
        if i == len(df) or keys[i] != keys[start]:
            seg = slice(start, i)
            hh, ll = h[seg], l[seg]
            b = HBar(o[start], hh.max(), ll.min(), c[i - 1], df.index[start], start, i - 1,
                     start + int(np.argmax(hh)), start + int(np.argmin(ll)))
            if ph is not None:
                b.ph = np.nanmax(ph[seg]) if np.isfinite(ph[seg]).any() else np.nan
                b.pl = np.nanmin(pl[seg]) if np.isfinite(pl[seg]).any() else np.nan
            bars.append(b)
            start = i
    return bars[::-1][:n]


# ─────────────────────────── CRT: captura C2 + CISD ───────────────────────────
def cap_dir(arr: list[HBar], i: int, alive: bool) -> int:
    """1 compra, -1 venda, 0 nada (CapDir do CRT Simplificado)."""
    c2, c1 = arr[i], arr[i + 1]
    be = c2.h > c1.h and c2.c < c1.h
    bu = c2.l < c1.l and c2.c > c1.l
    if alive and i > 0:
        for k in range(i):
            be = be and arr[k].h <= c2.h
            bu = bu and arr[k].l >= c2.l
    if not (be or bu):
        return 0
    if bu and not be:
        return 1
    if be and not bu:
        return -1
    return 1 if c2.c >= c2.o else -1


def find_cisd_level(o: np.ndarray, c: np.ndarray, ext: int, bias: int):
    """FindCISDLevel (@athenav135): do extremo para trás, a 1ª vela da cor 'bias' dá o nível na abertura;
    a sequência da mesma cor atrás dela leva o nível à abertura mais antiga. Dojis são ignorados."""
    price, idx, found = np.nan, None, False
    for j in range(ext, max(ext - 500, -1), -1):
        att = 1 if c[j] > o[j] else -1 if c[j] < o[j] else 0
        if att == 0:
            continue
        if not found:
            if att == bias:
                found, price, idx = True, o[j], j
        else:
            if att != bias:
                break
            price, idx = o[j], j
    return price, idx


@dataclass
class Cap:
    tf: str
    lado: str  # "compra" / "venda"
    c2_t: str
    varrido: float  # nível do C1 tomado
    alvo: float  # extremo oposto do C1
    c2_ext: float  # extremo do C2
    cisd_nivel: float | None = None
    cisd_t: str | None = None
    alvo_ok: bool = False
    smt: bool = False
    viva: bool = True
    ote: list | None = None  # [62%, 70,5%, 79%] da perna extremo do C2 → ponto mais longe (só depois do CISD)
    ote_tocou: bool = False


def read_cap(df: pd.DataFrame, arr: list[HBar], i: int, d: int, tf: str, alive: bool, casas: int = 2) -> Cap:
    o, h, l, c = (df[k].to_numpy() for k in ("Open", "High", "Low", "Close"))
    c2, c1 = arr[i], arr[i + 1]
    bu = d > 0
    cp = Cap(tf, "compra" if bu else "venda", hora(c2.t), float(c1.l if bu else c1.h), float(c1.h if bu else c1.l),
             float(c2.l if bu else c2.h), viva=alive)
    if np.isfinite(c1.pl) and np.isfinite(c2.pl):
        cp.smt = bool(c2.pl >= c1.pl) if bu else bool(c2.ph <= c1.ph)
    seg = l[c2.oi:c2.ci + 1] if bu else h[c2.oi:c2.ci + 1]
    ext = c2.oi + (int(np.argmin(seg)) if bu else int(np.argmax(seg)))
    lvl, _ = find_cisd_level(o, c, ext, -1 if bu else 1)
    if np.isfinite(lvl):
        cp.cisd_nivel = float(lvl)
        last = len(df) - 1
        for j in range(ext + 1, last + 1):
            if cp.cisd_t is None:
                if (c[j] > lvl) if bu else (c[j] < lvl):
                    cp.cisd_t = hora(df.index[j])
            elif (h[j] >= c1.h) if bu else (l[j] <= c1.l):
                cp.alvo_ok = True
                break
        if cp.cisd_t is not None:
            cp.ote, cp.ote_tocou = ote_zona(h, l, ext, cp.c2_ext, bu, casas=casas)
    return cp


def ote_zona(h, l, ext: int, stop: float, bu: bool, faixa=(0.62, 0.705, 0.79), casas: int = 2):
    """OTE (retração 62-79%) da perna que sai do extremo do C2. O fim da perna acompanha o preço até
    a 1ª volta à zona; depois disso fica fixo. Retorna ([62%, 70,5%, 79%], tocou)."""
    topo = None
    for j in range(ext, len(h)):
        if topo is not None:
            z62 = topo - faixa[0] * (topo - stop)
            if (l[j] <= z62) if bu else (h[j] >= z62):
                return [round(float(topo - f * (topo - stop)), casas) for f in faixa], True
        v = h[j] if bu else l[j]
        topo = v if topo is None else (max(topo, v) if bu else min(topo, v))
    return [round(float(topo - f * (topo - stop)), casas) for f in faixa], False


def _principal(cands: list[tuple[int, Cap]]) -> Cap | None:
    """Captura principal do mapa, da mais nova para a mais velha.

    Regra (correção 23/12/2026, caso ouro 2AM): a vela seguinte a uma captura
    com CISD confirmado é a C3/expansão dela — se ela varrer o extremo oposto
    e fechar dentro, isso NÃO é uma reversão nova e não substitui a captura
    principal (killzone/SMT só reforçam). A contrária só vira principal quando
    a anterior já entregou o alvo (extremo oposto do C1) E ela tem CISD
    próprio, ou quando a anterior é invalidada (some dos candidatos vivos,
    porque uma vela posterior passou do extremo do C2).
    """
    if not cands:
        return None
    pi, principal = cands[0]
    for i, cap in cands[1:]:
        if cap.lado == principal.lado:
            continue
        imediata = pi == i - 1  # a principal é a vela logo depois desta captura (C3)
        if imediata and cap.cisd_t and not (cap.alvo_ok and principal.cisd_t):
            pi, principal = i, cap
    return principal


def live_capture(df: pd.DataFrame, sec: int, tf: str, n: int = 6, pair=None, cyc_h: int = 18, casas: int = 2) -> tuple[Cap | None, list[Cap]]:
    """Captura principal viva do mapa (linha do checklist) + capturas recentes (histórico)."""
    arr = build_htf(df, sec, n, pair, cyc_h)
    cands, hist = [], []
    for i in range(len(arr) - 1):
        da = cap_dir(arr, i, True)
        if da != 0:
            cands.append((i, read_cap(df, arr, i, da, tf, True, casas)))
        d = cap_dir(arr, i, False)
        if d != 0 and len(hist) < 2:
            hist.append(read_cap(df, arr, i, d, tf, da != 0, casas))
    return _principal(cands), hist


# ─────────────────────────── Zona Key (Volume Key v1.4) ───────────────────────────
@dataclass
class Zona:
    dir: int
    bH: float
    bL: float
    fT: float
    fB: float
    aT: pd.Timestamp
    born: int
    live: bool = True
    touch: int = 0
    inZ: bool = False
    gap: int = 0
    entrada_t: str | None = None


def zona_key(df: pd.DataFrame, piv_l=1, piv_r=7, blk_n=20, oa=26, ai=40, pad_gap=100, htf_sec=3600, cyc_h: int = 18) -> list[Zona]:
    o, h, l, c = (df[k].to_numpy() for k in ("Open", "High", "Low", "Close"))
    n = len(df)
    hk = htf_keys(df.index, htf_sec, cyc_h)
    # máx./mín. da vela 1H anterior à vela 1H de cada barra
    uniq, first = np.unique(hk, return_index=True)
    order = np.argsort(first)
    uniq, first = uniq[order], first[order]
    hh = {k: h[hk == k].max() for k in uniq}
    ll = {k: l[hk == k].min() for k in uniq}
    prev_of = {uniq[i]: uniq[i - 1] for i in range(1, len(uniq))}

    def swept(d, ext, a):
        p = prev_of.get(hk[a])
        if p is None:
            return False
        return ext > hh[p] if d == -1 else ext < ll[p]

    phP, phI, plP, plI = [], [], [], []
    zonas: list[Zona] = []
    for t in range(n):
        # pivôs (ta.pivothigh / pivotlow com piv_l à esquerda e piv_r à direita)
        p = t - piv_r
        if p - piv_l >= 0:
            win_h = h[p - piv_l:t + 1]
            if h[p] == win_h.max() and (h[p - piv_l:p] < h[p]).all() and (h[p + 1:t + 1] < h[p]).all():
                phP.append(h[p]); phI.append(p)
            win_l = l[p - piv_l:t + 1]
            if l[p] == win_l.min() and (l[p - piv_l:p] > l[p]).all() and (l[p + 1:t + 1] > l[p]).all():
                plP.append(l[p]); plI.append(p)
        while phI and t - phI[0] > 300:
            phI.pop(0); phP.pop(0)
        while plI and t - plI[0] > 300:
            plI.pop(0); plP.pop(0)

        # atualiza as zonas vivas
        for u in list(zonas):
            if u.live and t > u.born:
                in_now = h[t] >= u.bL and l[t] <= u.bH
                entry = in_now and not u.inZ
                u.inZ = bool(in_now)
                inv = (c[t] > u.bH) if u.dir == -1 else (c[t] < u.bL)
                if entry and not inv:
                    u.touch += 1
                    u.entrada_t = hora(df.index[t])
                if inv:
                    zonas.remove(u)
                elif h[t] >= u.bH and l[t] <= u.bL:
                    u.live = False
                elif in_now:
                    u.gap = 0
                else:
                    u.gap += 1
                    if u.gap >= pad_gap:
                        u.live = False

        for d, (pp, pi) in ((-1, (plP, plI)), (1, (phP, phI))):
            # f_uniTake: fechamento rompe pivô ainda não rompido
            oI = None
            for k in range(len(pp) - 1, -1, -1):
                if (c[t] < pp[k]) if d == -1 else (c[t] > pp[k]):
                    if oI is None:
                        oI = pi[k]
                    pp.pop(k); pi.pop(k)
            if oI is None:
                continue
            offO = t - oI
            if not (1 <= offO <= 460):
                continue
            best = 0  # f_uniExt
            for k in range(offO):
                if (h[t - k] >= h[t - best]) if d == -1 else (l[t - k] <= l[t - best]):
                    best = k
            offA = best
            a = t - offA
            ext = h[a] if d == -1 else l[a]
            if offO - offA > oa or offA > ai:
                continue
            if any(z.dir == d and z.aT == df.index[a] for z in zonas):
                continue
            if not swept(d, ext, a):
                continue
            # f_uniBlock
            lim = min(470, t)
            j = offO
            while j < lim and ((c[t - j] >= o[t - j]) if d == -1 else (c[t - j] <= o[t - j])):
                j += 1
            bH, bL = h[t - j], l[t - j]
            k, cnt = j, 1
            while k + 1 < lim and cnt < blk_n and ((c[t - k - 1] < o[t - k - 1]) if d == -1 else (c[t - k - 1] > o[t - k - 1])):
                k += 1; cnt += 1
                bH, bL = max(bH, h[t - k]), min(bL, l[t - k])
            # f_uniFvg
            mid = (bH + bL) / 2
            fT = fB = None
            bestd = None
            top = min(offA, 470) - 2
            for k in range(0, top + 1):
                if t - k - 2 < 0:
                    break
                isF = (h[t - k] < l[t - k - 2]) if d == -1 else (l[t - k] > h[t - k - 2])
                if isF:
                    tt = l[t - k - 2] if d == -1 else l[t - k]
                    bb = h[t - k] if d == -1 else h[t - k - 2]
                    if bb < bH and tt > bL:
                        dist = abs((tt + bb) / 2 - mid)
                        if bestd is None or dist < bestd:
                            bestd, fT, fB = dist, tt, bb
            if fT is None:
                continue  # modo "Zona Key": só zonas com FVG
            for z in zonas:
                if z.dir == d:
                    z.live = False
            zonas.append(Zona(d, float(bH), float(bL), float(fT), float(fB), df.index[a], t))
    return zonas


# ─────────────────────────── GEX ───────────────────────────
def gex_toques(df: pd.DataFrame, nivel: float, desde: pd.Timestamp, zona_pct: float = 0.10):
    """Toques (episódios) no nível desde 'desde'. Retorna lista de horários de início de cada toque."""
    if nivel is None or not np.isfinite(nivel):
        return []
    sub = df[df.index >= desde]
    if sub.empty:
        return []
    zw = sub["Close"].to_numpy() * zona_pct / 100
    toc = (sub["High"].to_numpy() >= nivel - zw) & (sub["Low"].to_numpy() <= nivel + zw)
    ini = toc & ~np.r_[False, toc[:-1]]
    return [hora(t) for t in sub.index[ini]]


# ─────────────────────────── util ───────────────────────────
def hora(ts) -> str:
    return pd.Timestamp(ts).tz_convert(NY).strftime("%Y-%m-%d %H:%M")


def em_killzone(ts: pd.Timestamp, kzs: list[dict]) -> str | None:
    t = ts.tz_convert(NY).time()
    for kz in kzs:
        a, b = dtime.fromisoformat(kz["de"]), dtime.fromisoformat(kz["ate"])
        if a <= t < b:
            return kz["nome"]
    return None


def perfil_dia(df: pd.DataFrame, linhas: int = 120, va: float = 0.70, cyc_h: int = 18, casas: int = 2) -> dict | None:
    """Perfil de volume do dia (ciclo do ativo em NY): POC, VAH e VAL.
    O volume de cada vela é espalhado por igual entre as faixas de preço que ela tocou.
    Sem volume (índices), usa o tempo (cada vela vale 1)."""
    if df is None or not len(df):
        return None
    ny = df.index.tz_convert(NY)
    ult = ny[-1]
    ini = ult.normalize() + pd.Timedelta(hours=cyc_h)
    if ult < ini:
        ini -= pd.Timedelta(days=1)
    d = df[ny >= ini]
    antes = df[ny < ini]
    ref = float(antes["Close"].iloc[-1]) if len(antes) else float(d["Open"].iloc[0]) if len(d) else None
    if len(d) < 3:
        return None
    lo, hi = float(d["Low"].min()), float(d["High"].max())
    if hi <= lo:
        return None
    passo = (hi - lo) / linhas
    vol = d["Volume"].fillna(0).to_numpy(dtype=float)
    if vol.sum() <= 0:
        vol = np.ones(len(d))
    hist = np.zeros(linhas)
    for h, l, v in zip(d["High"].to_numpy(), d["Low"].to_numpy(), vol):
        a = min(int((l - lo) / passo), linhas - 1)
        b = min(int((h - lo) / passo), linhas - 1)
        hist[a:b + 1] += v / (b - a + 1)
    p = int(hist.argmax())
    a = b = p
    alvo, soma = hist.sum() * va, hist[p]
    while soma < alvo and (a > 0 or b < linhas - 1):
        cima = hist[b + 1] if b < linhas - 1 else -1
        baixo = hist[a - 1] if a > 0 else -1
        if cima >= baixo:
            b += 1; soma += hist[b]
        else:
            a -= 1; soma += hist[a]
    meio = lambda i: lo + (i + 0.5) * passo  # noqa: E731
    return {"poc": round(meio(p), casas), "vah": round(lo + (b + 1) * passo, casas), "val": round(lo + a * passo, casas),
            "desde": hora(d.index[0]), "abertura": round(ref, casas), "volume": bool(d["Volume"].fillna(0).sum() > 0)}
