"""Registro de todas as ferramentas MCP."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from bitrix24_mcp.registry import RegistroContas
from bitrix24_mcp.tools import catalogos, contas, conversas, crm, historico, mensagens, outros


def registrar_todas(mcp: MCPServer, reg: RegistroContas) -> None:
    contas.registrar(mcp, reg)
    crm.registrar(mcp, reg)
    catalogos.registrar(mcp, reg)
    outros.registrar(mcp, reg)
    conversas.registrar(mcp, reg)
    mensagens.registrar(mcp, reg)
    historico.registrar(mcp, reg)
