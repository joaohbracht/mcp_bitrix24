"""Logging exclusivamente em stderr, com alias da conta e mascaramento de segredos.

Em transporte stdio, stdout é reservado ao protocolo MCP. Nada pode ser escrito lá.
"""

from __future__ import annotations

import logging
import sys

from bitrix24_mcp.sanitize import mascarar_segredos

FORMATO = "%(asctime)s %(levelname)s [conta=%(conta)s] %(name)s: %(message)s"


class FiltroContaEMascara(logging.Filter):
    """Garante o atributo ``conta`` e mascara webhooks/tokens em toda linha de log."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "conta"):
            record.conta = "-"
        try:
            mensagem = record.getMessage()
        except Exception:  # pragma: no cover - formatação defeituosa
            mensagem = str(record.msg)
        record.msg = mascarar_segredos(mensagem)
        record.args = None
        return True


def blindar_loggers_http() -> None:
    """httpx/httpcore registram a URL completa (com o token do webhook) em INFO/DEBUG.
    Silencia-os e, por garantia, aplica o filtro de máscara diretamente neles."""
    for nome in ("httpx", "httpcore"):
        lg = logging.getLogger(nome)
        lg.setLevel(logging.WARNING)
        if not any(isinstance(f, FiltroContaEMascara) for f in lg.filters):
            lg.addFilter(FiltroContaEMascara())


def configurar_logging(nivel: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(FORMATO))
    handler.addFilter(FiltroContaEMascara())

    raiz = logging.getLogger()
    for h in list(raiz.handlers):
        raiz.removeHandler(h)
    raiz.addHandler(handler)
    raiz.setLevel(getattr(logging, (nivel or "INFO").upper(), logging.INFO))

    blindar_loggers_http()


def logger_da_conta(nome: str, alias: str) -> logging.LoggerAdapter:
    return logging.LoggerAdapter(logging.getLogger(nome), {"conta": alias})
