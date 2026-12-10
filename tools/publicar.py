"""Publica a linha oficial do dia (ex.: a do colega) no painel.
Uso: LINHA="US500|7250.56|7080.31|7160.43|V:+ C:-;NAS100|..." python tools/publicar.py"""
import json, os, sys
from datetime import datetime, timezone
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gex

linha = os.environ.get("LINHA", "").strip().strip('"').strip("'")
if not linha:
    raise SystemExit("LINHA vazia")
agora = datetime.now(timezone.utc)
agora_ny = agora.astimezone(gex.NY)
caminho = os.path.join(gex.PASTA, "niveis_dia.json")
fixo = gex.ler_json(caminho, {})
niveis = fixo.get("niveis", {}) if fixo.get("data") == agora_ny.date().isoformat() else {}
validos = []
for par in linha.split(";"):
    p = [x.strip() for x in par.split("|")]
    if len(p) < 4 or p[0].upper() not in gex.ACTIVOS:
        print("Ignorado:", par); continue
    nome = p[0].upper()
    cw, gf, pw = float(p[1]), float(p[2]), float(p[3])
    gr = p[4] if len(p) >= 5 else ""
    v = "+" if "V:+" in gr else "-"; c = "+" if "C:+" in gr else "-"
    n = niveis.get(nome, {})
    n.update({"cw": cw, "gf": gf, "pw": pw, "vanna": v, "charm": c, "tv": "|".join(p[:5]) if gr else "|".join(p[:4]), "manual": True})
    niveis[nome] = n
    validos.append(nome)
    print("OK ->", n["tv"])
if not validos:
    raise SystemExit("Nenhum ativo reconhecido na linha")
ordem = list(gex.ACTIVOS)
fixo = {"data": agora_ny.date().isoformat(), "gerado": agora.isoformat(timespec="seconds"),
        "hora_ny": agora_ny.strftime("%H:%M"), "manual": True, "niveis": niveis,
        "cadeia_tv": ";".join(niveis[k]["tv"] for k in ordem if k in niveis and niveis[k].get("tv"))}
json.dump(fixo, open(caminho, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))

# aplica já no data.json para a página mudar sem esperar a próxima rodada
dpath = os.path.join(gex.PASTA, "data.json")
data = gex.ler_json(dpath, {})
for a in data.get("ativos", []):
    n = niveis.get(a["nome"])
    if n:
        for k in ("cw", "gf", "pw", "vanna", "charm", "tv"):
            a[k] = n[k]
data["cadeia_tv"] = fixo["cadeia_tv"]
data["fixo"] = {"data": fixo["data"], "gerado": fixo["gerado"], "hora_ny": fixo["hora_ny"], "hoje": True, "manual": True}
json.dump(data, open(dpath, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
print(f"Publicado como níveis do dia {fixo['data']} ({fixo['hora_ny']} NY): {', '.join(validos)}")
