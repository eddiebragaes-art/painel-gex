"""Leitura do dia por ativo, escrita por regras fixas a partir do checklist (sem IA, sem custo).

Segue a forma de leitura da equipe:
viés (capturas C2 + CISD nos tempos maiores e posição em relação às zonas GEX) → o que atrapalha →
o que esperar para entrar (volta à zona + CISD de 5m) → stop, alvos → o que invalida → "sem CISD de 5m na zona, fico de fora".
É estudo, não recomendação.
"""
from __future__ import annotations

PESO = {"D": 3, "7H": 3, "4H": 2, "90m": 1, "1H": 1}
ORDEM = ["D", "7H", "4H", "90m", "1H"]
MAIORES = ("D", "7H", "4H")


def f(x, casas=2):
    return "—" if x is None else f"{x:.{casas}f}"


def _vivas(mapas):
    """Capturas de pé (sem alvo do C1 atingido), por tempo."""
    out = {}
    for m in mapas:
        c = m.get("cap")
        if c and not c.get("alvo_ok"):
            out[m["tf"]] = c
    return out


def _entregues(mapas):
    """Capturas com CISD que já bateram o alvo do C1, por tempo."""
    out = {}
    for m in mapas:
        c = m.get("cap")
        if c and c.get("alvo_ok") and c.get("cisd_t"):
            out[m["tf"]] = c
    return out


def _pontos(caps):
    pontos = {"venda": 0.0, "compra": 0.0}
    for tf, c in caps.items():
        pontos[c["lado"]] += PESO.get(tf, 1) * (1.0 if c.get("cisd_t") else 0.5)
    return pontos


def _dominante(caps, pontos):
    dif = pontos["venda"] - pontos["compra"]
    vies = "venda" if dif >= 2 else "compra" if dif <= -2 else None
    if vies and not any(tf in MAIORES and c["lado"] == vies for tf, c in caps.items()):
        return None  # só tempos menores: não basta para viés
    return vies


def gerar(at: dict) -> dict:
    casas = int(at.get("decimais", 2))
    f = lambda x: "—" if x is None else f"{x:.{casas}f}"  # noqa: E731
    preco = at["preco"]
    g = at.get("gex") or {}
    cw, gf, pw = g.get("cw"), g.get("gf"), g.get("pw")
    caps = _vivas(at["mapas"])
    caps = dict(sorted(caps.items(), key=lambda kv: ORDEM.index(kv[0]) if kv[0] in ORDEM else 9))

    pontos = _pontos(caps)
    vies = _dominante(caps, pontos)
    vies_estado = "vivo" if vies else None
    caps_ref = caps
    if not vies:
        # Sem viés vivo: se as capturas já entregues (alvo/DOL) dominam num
        # lado, o estado é "lado entregue / não perseguir" — não sem direção.
        # SEM DIREÇÃO só com tempos maiores divididos ou sem captura.
        entregues = _entregues(at["mapas"])
        entregues = dict(sorted(entregues.items(),
                                key=lambda kv: ORDEM.index(kv[0]) if kv[0] in ORDEM else 9))
        vies = _dominante(entregues, _pontos(entregues))
        if vies:
            vies_estado = "entregue"
            caps_ref = entregues

    pt, es = [], []

    def add(a, b):
        pt.append(a)
        es.append(b)

    # ── viés
    if vies is None:
        add("**Viés:** sem direção clara. As capturas dos tempos maiores estão divididas ou sem CISD.",
            "**Sesgo:** sin dirección clara. Las capturas de los tiempos mayores están divididas o sin CISD.")
    else:
        a_favor = [tf for tf, c in caps_ref.items() if c["lado"] == vies]
        def rotulo(tf, lado_txt, cisd_txt, sem_txt):
            c = caps_ref[tf]
            h = (c.get("c2_t") or "")[-5:]
            return (f"{tf} captura das {h} de {lado_txt}" if h else f"{tf} C2 de {lado_txt}") \
                + (" + SMT" if c.get("smt") else "") \
                + (f" + CISD {c['cisd_t'][-5:]}" if c.get("cisd_t") else sem_txt)
        itens_pt = [rotulo(tf, vies, "CISD", " (sem CISD)") for tf in a_favor]
        lado_es = "venta" if vies == "venda" else "compra"
        itens_es = [rotulo(tf, lado_es, "CISD", " (sin CISD)").replace("captura das", "captura de las") for tf in a_favor]
        ctx_pt, ctx_es = "", ""
        if pw is not None and preco < pw:
            if vies == "venda":
                ctx_pt, ctx_es = f"preço abaixo da Put Wall ({f(pw)}) = venda de continuação", f"precio debajo de la Put Wall ({f(pw)}) = venta de continuación"
            else:
                ctx_pt, ctx_es = f"preço abaixo da Put Wall ({f(pw)}): compra só se recuperar a Put Wall (compra CRT)", f"precio debajo de la Put Wall ({f(pw)}): compra solo si recupera la Put Wall (compra CRT)"
        elif cw is not None and preco > cw:
            if vies == "compra":
                ctx_pt, ctx_es = f"preço acima da Call Wall ({f(cw)}) = compra de rompimento", f"precio arriba de la Call Wall ({f(cw)}) = compra de ruptura"
            else:
                ctx_pt, ctx_es = f"preço acima da Call Wall ({f(cw)}): venda só se perder a Call Wall (venda CRT)", f"precio arriba de la Call Wall ({f(cw)}): venta solo si pierde la Call Wall (venta CRT)"
        elif gf is not None:
            if preco >= gf:
                ctx_pt, ctx_es = f"preço acima da Gamma Flip ({f(gf)}): regime calmo, faixa entre as walls", f"precio arriba de la Gamma Flip ({f(gf)}): régimen calmo, rango entre las walls"
            else:
                ctx_pt, ctx_es = f"preço abaixo da Gamma Flip ({f(gf)}): regime agitado, movimentos maiores", f"precio debajo de la Gamma Flip ({f(gf)}): régimen agitado, movimientos mayores"
        if vies_estado == "entregue":
            add(f"**Viés de {vies} entregue:** " + " · ".join(itens_pt)
                + " — alvo/DOL já batido, essa perna já entregou. Não perseguir preço"
                + (f" · {ctx_pt}" if ctx_pt else "") + ".",
                f"**Sesgo de {lado_es} entregado:** " + " · ".join(itens_es)
                + " — objetivo/DOL ya alcanzado, esa pierna ya entregó. No perseguir precio"
                + (f" · {ctx_es}" if ctx_es else "") + ".")
        else:
            add(f"**Viés de {vies}:** " + " · ".join(itens_pt) + (f" · {ctx_pt}" if ctx_pt else "") + ".",
                f"**Sesgo de {lado_es}:** " + " · ".join(itens_es) + (f" · {ctx_es}" if ctx_es else "") + ".")

    # ── o que atrapalha
    if vies:
        contra = [tf for tf, c in caps.items() if c["lado"] != vies and c.get("cisd_t")]
        if contra:
            add("**Atrapalha:** CISD contra no " + ", ".join(contra) + ". Pode ser só uma correção antes de seguir o viés.",
                "**Molesta:** CISD en contra en " + ", ".join(contra) + ". Puede ser solo una corrección antes de seguir el sesgo.")
        else:
            add("**Atrapalha:** nada relevante contra nos tempos menores.", "**Molesta:** nada relevante en contra en los tiempos menores.")

    # ── plano
    if vies:
        venda = vies == "venda"
        ref = None
        for tf in ("D", "7H", "4H", "90m", "1H"):
            c = caps_ref.get(tf)
            if c and c["lado"] == vies:
                ref = (tf, c)
                break
        tf_ref, c_ref = ref
        zona = None
        for z in reversed(at.get("zonas", [])):
            if z["viva"] and z["lado"] == vies:
                zona = z
                break
        # zona de retorno: Zona Key viva do lado do viés, senão a wall mais próxima no caminho de volta
        if zona:
            volta_pt, volta_es = f"a Zona Key {f(zona['de'])}–{f(zona['ate'])}", f"la Zona Key {f(zona['de'])}–{f(zona['ate'])}"
        elif venda and pw is not None and preco < pw:
            volta_pt, volta_es = f"a Put Wall ({f(pw)})", f"la Put Wall ({f(pw)})"
        elif not venda and cw is not None and preco > cw:
            volta_pt, volta_es = f"a Call Wall ({f(cw)})", f"la Call Wall ({f(cw)})"
        elif c_ref.get("cisd_nivel") is not None:
            volta_pt, volta_es = f"o nível do CISD {tf_ref} ({f(c_ref['cisd_nivel'])})", f"el nivel del CISD {tf_ref} ({f(c_ref['cisd_nivel'])})"
        else:
            volta_pt, volta_es = f"a zona do C2 {tf_ref}", f"la zona del C2 {tf_ref}"
        # alvos: extremo do C1, depois o próximo nível GEX no caminho
        alvo1 = c_ref.get("alvo")
        seguintes = sorted([x for x in (gf, pw, cw) if x is not None and (x < (alvo1 or preco) if venda else x > (alvo1 or preco))],
                           reverse=venda)
        alvo2 = seguintes[0] if seguintes else None
        nome2 = {gf: "Gamma Flip", pw: "Put Wall", cw: "Call Wall"}.get(alvo2, "") if alvo2 is not None else ""
        lado_es = "venta" if venda else "compra"
        add(f"**Plano:** esperar o preço voltar até {volta_pt}, {'falhar' if venda else 'segurar'} e dar **CISD de 5m de {vies}**. "
            f"Stop {'acima' if venda else 'abaixo'} do extremo do C2 {tf_ref} ({f(c_ref.get('c2_ext'))}). "
            f"Alvo 1: {'mínima' if venda else 'máxima'} do C1 ({f(alvo1)})" + (f", depois {nome2} ({f(alvo2)})" if alvo2 is not None else "") + ".",
            f"**Plan:** esperar que el precio vuelva hasta {volta_es}, {'falle' if venda else 'sostenga'} y dé **CISD de 5m de {lado_es}**. "
            f"Stop {'arriba' if venda else 'debajo'} del extremo del C2 {tf_ref} ({f(c_ref.get('c2_ext'))}). "
            f"Objetivo 1: {'mínimo' if venda else 'máximo'} del C1 ({f(alvo1)})" + (f", después {nome2} ({f(alvo2)})" if alvo2 is not None else "") + ".")
        # ── invalidação
        if venda and pw is not None and preco < pw:
            add(f"**Invalida:** fechar acima da Put Wall ({f(pw)}) vira leitura de compra CRT.",
                f"**Invalida:** cerrar arriba de la Put Wall ({f(pw)}) cambia a lectura de compra CRT.")
        elif not venda and cw is not None and preco > cw:
            add(f"**Invalida:** fechar abaixo da Call Wall ({f(cw)}) vira leitura de venda CRT.",
                f"**Invalida:** cerrar debajo de la Call Wall ({f(cw)}) cambia a lectura de venta CRT.")
        else:
            add(f"**Invalida:** passar do extremo do C2 {tf_ref} ({f(c_ref.get('c2_ext'))}).",
                f"**Invalida:** superar el extremo del C2 {tf_ref} ({f(c_ref.get('c2_ext'))}).")
    else:
        add("**Plano:** esperar uma vela de 4H capturar a anterior (Londres, London Lunch ou Nova York) e confirmar com CISD de 5m.",
            "**Plan:** esperar que una vela de 4H capture la anterior (Londres, London Lunch o Nueva York) y confirme con CISD de 5m.")

    add("Sem CISD de 5m na zona, fico de fora.", "Sin CISD de 5m en la zona, me quedo fuera.")
    return {"vies": vies, "vies_estado": vies_estado, "pontos": pontos, "pt": pt, "es": es}
