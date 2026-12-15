# syntax=docker/dockerfile:1

# ---------- Estágio 1: build das dependências em um venv isolado ----------
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /build
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --upgrade pip && pip install .

# ---------- Estágio 2: imagem final enxuta, sem ferramentas de build ----------
FROM python:3.12-slim

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN groupadd --system --gid 10001 mcp \
 && useradd --system --uid 10001 --gid mcp --no-create-home --shell /usr/sbin/nologin mcp

COPY --from=builder /opt/venv /opt/venv

USER mcp:mcp
WORKDIR /tmp

# Transporte stdio: o Claude Desktop inicia o container com `docker run -i`.
# Somente o protocolo MCP vai para stdout; logs vão para stderr.
ENTRYPOINT ["python", "-m", "bitrix24_mcp"]
