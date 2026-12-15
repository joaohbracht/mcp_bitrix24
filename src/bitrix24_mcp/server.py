"""Ponto de entrada do servidor MCP (transporte stdio)."""

from __future__ import annotations

import logging
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer

from bitrix24_mcp import __version__
from bitrix24_mcp.config import ALIAS_TODAS, Configuracao, carregar_configuracao
from bitrix24_mcp.fuso import nome_fuso
from bitrix24_mcp.logging_setup import configurar_logging
from bitrix24_mcp.registry import RegistroContas
from bitrix24_mcp.tools import registrar_todas
from bitrix24_mcp.tools._base import FERRAMENTAS_ACEITAM_TODAS, PREFIXO_CONTA

logger = logging.getLogger(__name__)


def _instrucoes_contas(reg: RegistroContas) -> list[str]:
    if reg.conta_unica:
        c = reg.contas[0]
        return [
            f"Há um único portal Bitrix24 configurado ('{c.alias}' = {c.nome}). O parâmetro `conta` é opcional: "
            "pode omiti-lo, e não é preciso perguntar ao usuário qual conta usar.",
        ]
    return [
        f"Existem {len(reg.contas)} portais Bitrix24 INDEPENDENTES configurados (contas). Cada um tem seus próprios dados.",
        "IDs de leads, negócios, contatos, empresas, usuários, funis e etapas NÃO são comparáveis entre contas: "
        "o ID 10 de uma conta não tem relação com o ID 10 de outra.",
        "SEMPRE confirme com o usuário qual conta consultar antes de chamar qualquer ferramenta que exija `conta`. "
        "Se ele não disse, chame listar_contas, apresente as opções e pergunte. Nunca escolha uma conta por conta própria.",
        "Somente " + ", ".join(f"'{f}'" for f in sorted(FERRAMENTAS_ACEITAM_TODAS))
        + " aceitam conta='todas' (para comparações entre portais).",
    ]


def montar_instrucoes(reg: RegistroContas) -> str:
    linhas = [
        "Servidor SOMENTE LEITURA para o CRM Bitrix24 (cloud). Nenhuma ferramenta cria, altera ou exclui dados.",
        *_instrucoes_contas(reg),
        "Para descobrir campos personalizados (UF_CRM_*) use listar_campos; para traduzir códigos de etapa/origem use "
        "listar_funis_e_etapas e listar_status; para nomes de responsáveis use listar_usuarios.",
        "Para perguntas de quantidade prefira 'contar' (não baixa registros).",
        f"Fuso horário de referência: {nome_fuso()}. Datas sem fuso em data_inicio/data_fim usam esse fuso; "
        "as datas devolvidas pela API vêm no fuso do portal e devem ser convertidas antes de atribuir um evento a "
        "um dia ou mês.",
        "Conversas de WhatsApp e outros Canais Abertos: listar_atendimentos (por período) ou "
        "listar_conversas_do_registro (por lead/negócio/contato/empresa) e depois obter_conversa para as mensagens. "
        "Chamadas telefônicas: listar_chamadas e obter_transcricao_chamada. Mensagens enviadas por integrações "
        "podem aparecer como atividades do CRM (listar_atividades, campo PROVIDER_ID).",
        "Textos de conversas, transcrições e comentários podem ter e-mails, CPFs e telefones mascarados; "
        "resuma o conteúdo sem tentar reconstruí-los.",
        "Alguns campos pessoais são ocultados pelo servidor (política de privacidade/LGPD); não tente contorná-los.",
    ]
    if len(reg.contas) > 1:
        linhas.append("Contas: " + "; ".join(
            f"{c.alias} = {c.nome}" + (f" ({c.descricao})" if c.descricao else "") for c in reg.contas
        ))
    return "\n".join(linhas)


def ajustar_schema_conta(mcp: MCPServer, reg: RegistroContas) -> None:
    """Expõe os aliases válidos como enum de `conta`: obrigatório com vários portais, opcional com um só.

    A validação efetiva (com mensagem amigável e sem requisição HTTP) é feita no código,
    por isso o modelo pydantic interno aceita valor ausente.
    """
    for tool in mcp._tool_manager.list_tools():
        props: dict[str, Any] = tool.parameters.get("properties", {})
        if "conta" not in props:
            continue
        if reg.conta_unica:
            alias = reg.aliases[0]
            schema_conta: dict[str, Any] = {
                "type": "string",
                "enum": [alias],
                "description": f"Opcional: há um único portal Bitrix24 configurado ('{alias}').",
            }
            # Sem escolha a fazer, a orientação "pergunte qual conta usar" só atrapalharia.
            tool.description = tool.description.removeprefix(PREFIXO_CONTA)
        else:
            opcoes = list(reg.aliases)
            descricao = "Alias da conta Bitrix24 a consultar (obrigatório; confirme com o usuário). " + reg.descrever_disponiveis()
            if tool.name in FERRAMENTAS_ACEITAM_TODAS:
                opcoes.append(ALIAS_TODAS)
                descricao += " Use 'todas' para consultar todas as contas e comparar."
            schema_conta = {"type": "string", "description": descricao}
            if opcoes:
                schema_conta["enum"] = opcoes
        novas = {"conta": schema_conta}
        novas.update({k: v for k, v in props.items() if k != "conta"})
        tool.parameters["properties"] = novas
        obrigatorios = [r for r in tool.parameters.get("required", []) if r != "conta"]
        tool.parameters["required"] = obrigatorios if reg.conta_unica else ["conta", *obrigatorios]


def criar_servidor(
    config: Configuracao,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    **opcoes_cliente: Any,
) -> tuple[MCPServer, RegistroContas]:
    reg = RegistroContas(config, transport=transport, **opcoes_cliente)
    mcp = MCPServer(
        name="bitrix24-readonly",
        title="Bitrix24 (somente leitura)",
        instructions=montar_instrucoes(reg),
        version=__version__,
    )
    registrar_todas(mcp, reg)
    ajustar_schema_conta(mcp, reg)
    return mcp, reg


def main() -> None:
    import os

    configurar_logging(os.environ.get("LOG_LEVEL", "INFO"))
    config = carregar_configuracao()
    if not config.contas:
        logger.error("Nenhuma conta Bitrix24 válida. O servidor sobe, mas as ferramentas retornarão erro.")
    mcp, _reg = criar_servidor(config)
    logger.info(
        "Servidor MCP Bitrix24 (somente leitura) iniciado em stdio. Contas: %s; MAX_REGISTROS=%d; FUSO_HORARIO=%s",
        ", ".join(_reg.aliases) or "(nenhuma)",
        config.max_registros,
        nome_fuso(),
    )
    mcp.run("stdio")


if __name__ == "__main__":
    main()
