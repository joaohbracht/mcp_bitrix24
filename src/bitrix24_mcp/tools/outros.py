"""Ferramentas de atividades, usuários e tarefas."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from bitrix24_mcp.client import BitrixClient
from bitrix24_mcp.config import Conta
from bitrix24_mcp.registry import RegistroContas
from bitrix24_mcp.tools._base import (
    PREFIXO_CONTA,
    SOMENTE_LEITURA,
    ParamCampos,
    ParamConta,
    ParamFiltro,
    ParamLimite,
    ParamOrdenacao,
    executar,
    montar_lista,
    validar_ordenacao,
)

CAMPOS_TEXTO_ATIVIDADE = ("SUBJECT", "DESCRIPTION")
METODO_ACTIVITY_LIST = "crm.activity.list"
METODO_USER_GET = "user.get"


def resumir_usuario(u: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": u.get("ID"),
        "nome": u.get("NAME"),
        "sobrenome": u.get("LAST_NAME"),
        "email_corporativo": u.get("EMAIL"),
        "departamento_ids": u.get("UF_DEPARTMENT") or [],
    }


def registrar(mcp: MCPServer, reg: RegistroContas) -> None:
    @mcp.tool(
        description=PREFIXO_CONTA
        + "Lista atividades do CRM (ligações, e-mails, reuniões, mensagens, tarefas de CRM) com paginação automática. "
        "Para descobrir que tipos de atividade existem no portal (ex.: mensagens enviadas por integrações de "
        "WhatsApp/SMS), liste com campos=[\"ID\", \"TYPE_ID\", \"PROVIDER_ID\", \"PROVIDER_TYPE_ID\", \"SUBJECT\", \"DIRECTION\"]. "
        "TYPE_ID: 1=reunião, 2=chamada, 4=e-mail, 6=atividade de provedor/integração. DIRECTION: 1=entrada, 2=saída. "
        "Chamadas de telefonia têm PROVIDER_ID=\"VOXIMPLANT_CALL\". "
        'Filtros úteis: {"OWNER_TYPE_ID": 2, "OWNER_ID": 123} (atividades de um negócio; 1=lead, 2=negócio, '
        '3=contato, 4=empresa), {"RESPONSIBLE_ID": 5}, {"COMPLETED": "N"}, {">=CREATED": "2026-11-01"}.',
        annotations=SOMENTE_LEITURA,
    )
    async def listar_atividades(
        conta: ParamConta = None,
        filtro: ParamFiltro = None,
        campos: ParamCampos = None,
        ordenacao: ParamOrdenacao = None,
        limite: ParamLimite = None,
    ) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            params: dict[str, Any] = {"filter": dict(filtro or {})}
            select = reg.sanitizador.filtrar_select(campos)
            if select:
                params["select"] = select
            ordem = validar_ordenacao(ordenacao)
            if ordem:
                params["order"] = ordem
            res = await cli.listar(METODO_ACTIVITY_LIST, params, limite=limite, campo_id="ID")
            # Assunto/descrição trazem telefone e nome do contato (ex.: "Feita para +55 11 ...").
            for a in res.registros:
                if isinstance(a, dict):
                    for campo in CAMPOS_TEXTO_ATIVIDADE:
                        if campo in a:
                            a[campo] = reg.texto(a[campo])
            return montar_lista(reg, res, limite)

        return await executar(reg, conta, acao, ferramenta="listar_atividades")

    @mcp.tool(
        description=PREFIXO_CONTA
        + "Lista usuários (colaboradores) do portal retornando SOMENTE id, nome, sobrenome, e-mail "
        "corporativo e IDs de departamento. Use para traduzir ASSIGNED_BY_ID/RESPONSIBLE_ID em nomes. "
        'Filtros: {"ACTIVE": true}, {"ID": [1, 2, 3]}, {"%LAST_NAME": "sobrenome"}, {"UF_DEPARTMENT": 5}.',
        annotations=SOMENTE_LEITURA,
    )
    async def listar_usuarios(
        conta: ParamConta = None,
        filtro: ParamFiltro = None,
        limite: ParamLimite = None,
    ) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            params: dict[str, Any] = {"filter": dict(filtro or {}), "sort": "ID", "order": "ASC"}
            res = await cli.listar(METODO_USER_GET, params, limite=limite)
            res.registros = [resumir_usuario(u) for u in res.registros if isinstance(u, dict)]
            return montar_lista(reg, res, limite)

        return await executar(reg, conta, acao, ferramenta="listar_usuarios")
