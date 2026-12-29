"""Transforma issues "[Operação]" e "[Análise]" do dono do repositório em docs/journal.json e docs/analises.json."""
import json, os, re, sys
from datetime import datetime, timezone

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ev = json.load(open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8"))
acao, iss = ev.get("action"), ev["issue"]
titulo = iss.get("title") or ""
tipo = "operacao" if titulo.startswith("[Operação]") else "analise" if titulo.startswith("[Análise]") else None
if not tipo:
    print("issue sem modelo, ignorada"); sys.exit(0)
if iss.get("author_association") not in ("OWNER", "MEMBER", "COLLABORATOR"):
    print("autor sem permissão, ignorada"); sys.exit(0)
os.makedirs(os.path.join(RAIZ, "docs"), exist_ok=True)
# As duas listas sempre existem como lista válida (mesmo vazia): sem isso,
# analises.json nunca nascia no R2 e o app recebia 404 sem_dados.
for nome in ("journal.json", "analises.json"):
    caminho = os.path.join(RAIZ, "docs", nome)
    try:
        atual = json.load(open(caminho, encoding="utf-8"))
    except Exception:
        atual = None
    if not isinstance(atual, list):
        json.dump([], open(caminho, "w", encoding="utf-8"),
                  ensure_ascii=False, allow_nan=False)
arq = os.path.join(RAIZ, "docs", "journal.json" if tipo == "operacao" else "analises.json")
dados = json.load(open(arq, encoding="utf-8"))
dados = [d for d in dados if d.get("id") != iss["number"]]

def campos(corpo):
    out, chave = {}, None
    for bloco in re.split(r"^### ", corpo or "", flags=re.M)[1:]:
        cab, _, val = bloco.partition("\n")
        val = val.strip()
        out[cab.strip()] = "" if val == "_No response_" else val
    return out

def num(s):
    try:
        return float(str(s).replace(",", ".").replace("%", "").replace("R", "").strip())
    except ValueError:
        return None

if acao != "deleted":
    c = campos(iss.get("body"))
    base = {"id": iss["number"], "titulo": titulo.split("]", 1)[1].strip(), "criado": iss["created_at"]}
    if tipo == "operacao":
        r = num(c.get("Resultado (em R)"))
        base.update({"data": c.get("Data e hora", ""), "ativo": c.get("Ativo", ""), "setup": c.get("Setup", ""),
                     "sessao": c.get("Sessão", ""), "risco": num(c.get("Risco (%)")), "r": r,
                     "status": "WIN" if r and r > 0 else "LOSS" if r and r < 0 else "BE",
                     "nota": c.get("Comentário (opcional)", "")})
    else:
        base.update({"ativo": c.get("Ativo", ""), "texto": c.get("Análise", "")})
    dados.append(base)
dados.sort(key=lambda d: d["criado"], reverse=True)
json.dump(dados, open(arq, "w", encoding="utf-8"), ensure_ascii=False,
          indent=1, allow_nan=False)
print(tipo, acao, iss["number"], "->", os.path.basename(arq), len(dados), "itens")
