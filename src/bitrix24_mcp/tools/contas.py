"""Ferramenta listar_contas (sem acesso ao Bitrix; nunca expõe webhooks)."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from bitrix24_mcp.registry import RegistroContas
from bitrix24_mcp.tools._base import SOMENTE_LEITURA


def registrar(mcp: MCPServer, reg: RegistroContas) -> None:
    @mcp.tool(
        description=(
            "Lista as contas (portais Bitrix24 independentes) configuradas: alias, nome e descrição. "
            "Se houver mais de uma e o usuário não tiver dito qual consultar, mostre as opções e peça que ele "
            "escolha; não escolha por conta própria."
        ),
        annotations=SOMENTE_LEITURA,
    )
    async def listar_contas() -> dict[str, Any]:
        contas = [c.publico() for c in reg.contas]
        resposta: dict[str, Any] = {"quantidade": len(contas), "contas": contas}
        if not contas:
            resposta["aviso"] = "Nenhuma conta válida configurada. Verifique o .env do servidor (logs em stderr)."
        return resposta
