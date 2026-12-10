# Painel GEX

Painel web com os níveis de gamma (Call Wall, Gamma Flip, Put Wall) de 9 ativos:
US500, NAS100, US30, US2000, XAUUSD, XAGUSD, WTI, BTCUSDT e ETHUSDT.

- `gex.py` calcula os níveis com as opções do Yahoo Finance (mesma lógica do `niveles_tv.py`).
- `.github/workflows/atualizar.yml` roda o cálculo sozinho: a cada 15 min no pregão americano e de hora em hora no resto do tempo.
- `docs/` é a página (GitHub Pages). Os dados ficam em `docs/data.json` e `docs/history.json`.

Para atualizar na hora: aba **Actions** → **Atualizar níveis GEX** → **Run workflow**.

Painel informativo, não é recomendação de compra ou venda.
