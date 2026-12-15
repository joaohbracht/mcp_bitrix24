#!/usr/bin/env bash
# Gera dist/bitrix24.mcpb, a extensão do Claude Desktop (Mac e Windows).
# Requer Node.js (npx). Os webhooks NÃO entram no pacote: cada pessoa os informa na instalação.
set -euo pipefail

RAIZ="$(cd "$(dirname "$0")/.." && pwd)"
STAGE="$RAIZ/build/mcpb"
SAIDA="$RAIZ/dist/bitrix24.mcpb"
MCPB="@anthropic-ai/mcpb@2.1.2"

rm -rf "$STAGE"
mkdir -p "$STAGE/src" "$RAIZ/dist"

cp "$RAIZ/extensao/manifest.json" "$STAGE/"
cp "$RAIZ/pyproject.toml" "$RAIZ/README.md" "$RAIZ/LICENSE" "$STAGE/"
cp -R "$RAIZ/src/bitrix24_mcp" "$STAGE/src/"
find "$STAGE" \( -name "__pycache__" -o -name "*.egg-info" -o -name ".DS_Store" \) -prune -exec rm -rf {} +

# Trava de segurança: nada parecido com um webhook pode ir no pacote.
if grep -rEq "https://[^ ]+/rest/[0-9]+/[A-Za-z0-9]{8,}" "$STAGE"; then
  echo "ERRO: encontrei algo parecido com uma URL de webhook nos arquivos do pacote. Abortando." >&2
  exit 1
fi

npx -y "$MCPB" validate "$STAGE/manifest.json"
npx -y "$MCPB" pack "$STAGE" "$SAIDA"
echo "Pacote gerado: $SAIDA"
