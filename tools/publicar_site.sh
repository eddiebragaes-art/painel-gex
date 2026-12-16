#!/usr/bin/env bash
# Envia a pasta docs/ para o Cloudflare Pages (site com login dos alunos).
# Sem os segredos CLOUDFLARE_API_TOKEN e CLOUDFLARE_ACCOUNT_ID ele não faz nada.
# Nunca derruba o robô: qualquer erro aqui só vira aviso.
if [ -z "${CLOUDFLARE_API_TOKEN:-}" ] || [ -z "${CLOUDFLARE_ACCOUNT_ID:-}" ]; then
  echo "Cloudflare ainda não configurado: pulando publicação."
  exit 0
fi
PROJETO="${CF_PAGES_PROJECT:-painel-gex}"
timeout 180 npx --yes wrangler@4 pages deploy docs \
  --project-name="$PROJETO" --branch=main --commit-dirty=true >/tmp/wrangler.log 2>&1 \
  && echo "Site publicado no Cloudflare." \
  || { echo "::warning::Falha ao publicar no Cloudflare"; tail -20 /tmp/wrangler.log; }
exit 0
