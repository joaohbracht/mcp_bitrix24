"""Fuso horário de referência das análises.

Configurável pela variável FUSO_HORARIO (nome IANA, ex.: America/Sao_Paulo, America/Manaus,
Europe/Lisbon). Padrão: America/Sao_Paulo. As datas devolvidas pela API continuam no fuso do
portal; os filtros de período são enviados com o fuso explícito, para que "2026-11-01" signifique
meia-noite no fuso de referência, e não no fuso do servidor do Bitrix24.
"""

from __future__ import annotations

import logging
import os
from datetime import tzinfo
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)

PADRAO_FUSO = "America/Sao_Paulo"


@lru_cache(maxsize=8)
def _carregar(nome: str) -> tzinfo:
    try:
        return ZoneInfo(nome)
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning("FUSO_HORARIO inválido (%r); usando %s.", nome, PADRAO_FUSO)
        return ZoneInfo(PADRAO_FUSO)


def nome_fuso() -> str:
    valor = (os.environ.get("FUSO_HORARIO") or "").strip()
    # Placeholder ${...} não substituído pelo host (extensão .mcpb) conta como não definido.
    return PADRAO_FUSO if not valor or "${" in valor else valor


def fuso_padrao() -> tzinfo:
    """Fuso de referência atual (lido a cada chamada; o objeto é cacheado)."""
    return _carregar(nome_fuso())
