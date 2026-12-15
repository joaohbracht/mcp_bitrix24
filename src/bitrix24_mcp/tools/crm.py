"""Ferramentas de CRM: leads, negócios, contatos, empresas, campos e contagem."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from bitrix24_mcp.client import BitrixClient
from bitrix24_mcp.config import Conta
from bitrix24_mcp.registry import RegistroContas
from bitrix24_mcp.tools._base import (
    PREFIXO_CONTA,
    SOMENTE_LEITURA,
    ParamCampos,
    ParamConta,
    ParamDataFim,
    ParamDataInicio,
    ParamFiltro,
    ParamLimite,
    ParamOrdenacao,
    aplicar_periodo,
    executar,
    montar_lista,
    validar_ordenacao,
)
from bitrix24_mcp.tools._usuarios import anexar_nomes_responsaveis

# Métodos fixos por entidade (todos na allowlist; verificado em testes).
METODOS_CRM: dict[str, dict[str, str]] = {
    "lead": {"list": "crm.lead.list", "get": "crm.lead.get", "fields": "crm.lead.fields"},
    "negocio": {"list": "crm.deal.list", "get": "crm.deal.get", "fields": "crm.deal.fields"},
    "contato": {"list": "crm.contact.list", "get": "crm.contact.get", "fields": "crm.contact.fields"},
    "empresa": {"list": "crm.company.list", "get": "crm.company.get", "fields": "crm.company.fields"},
}
METODO_ITEM_FIELDS = "crm.item.fields"
METODO_ITEM_LIST = "crm.item.list"
METODO_ACTIVITY_LIST = "crm.activity.list"
METODO_CALL_STATS = "voximplant.statistic.get"
METODO_USER_GET = "user.get"

EntidadeCampos = Literal["lead", "negocio", "contato", "empresa", "smart_process"]
EntidadeContar = Literal["lead", "negocio", "contato", "empresa", "smart_process", "atividade", "chamada", "usuario"]
CampoData = Literal["DATE_CREATE", "DATE_MODIFY"]

ParamCampoData = Annotated[
    CampoData,
    Field(description="Campo de data usado por data_inicio/data_fim: DATE_CREATE (criação) ou DATE_MODIFY (última modificação)."),
]
ParamEntityTypeId = Annotated[
    int | None,
    Field(ge=1, description="entityTypeId do smart process (obrigatório quando entidade='smart_process'; veja listar_smart_processes)."),
]
ParamId = Annotated[int, Field(ge=1, description="ID do registro nesta conta.")]

# Nome real do campo de data em cada entidade, para DATE_CREATE / DATE_MODIFY.
CAMPOS_DATA: dict[str, tuple[str, str]] = {
    "lead": ("DATE_CREATE", "DATE_MODIFY"),
    "negocio": ("DATE_CREATE", "DATE_MODIFY"),
    "contato": ("DATE_CREATE", "DATE_MODIFY"),
    "empresa": ("DATE_CREATE", "DATE_MODIFY"),
    "atividade": ("CREATED", "LAST_UPDATED"),
    "chamada": ("CALL_START_DATE", "CALL_START_DATE"),
    "smart_process": ("createdTime", "updatedTime"),
}

NOMES = {"lead": "leads", "negocio": "negócios (deals)", "contato": "contatos", "empresa": "empresas"}


def campo_data_real(entidade: str, campo_data: str) -> str:
    if entidade not in CAMPOS_DATA:
        raise ValueError(f"Filtro por período não é suportado para a entidade '{entidade}'.")
    criacao, modificacao = CAMPOS_DATA[entidade]
    return criacao if campo_data == "DATE_CREATE" else modificacao


def resumir_campo(codigo: str, info: dict[str, Any], oculto: bool) -> dict[str, Any]:
    titulo = (
        info.get("formLabel")
        or info.get("listLabel")
        or info.get("filterLabel")
        or info.get("title")
        or codigo
    )
    saida: dict[str, Any] = {
        "codigo": codigo,
        "titulo": titulo,
        "tipo": info.get("type"),
        "multiplo": bool(info.get("isMultiple")),
        "obrigatorio": bool(info.get("isRequired")),
        "somente_leitura": bool(info.get("isReadOnly")),
    }
    if info.get("upperName") and info.get("upperName") != codigo:
        saida["codigo_original"] = info["upperName"]
    if info.get("statusType"):
        saida["tipo_status"] = info["statusType"]  # use em listar_status(entity_id=...)
    itens = info.get("items")
    if isinstance(itens, list) and itens:
        saida["opcoes"] = [{"id": i.get("ID"), "valor": i.get("VALUE")} for i in itens if isinstance(i, dict)]
    if oculto:
        saida["oculto"] = True
    return saida


def registrar(mcp: MCPServer, reg: RegistroContas) -> None:
    def criar_listar(entidade: str) -> None:
        metodo = METODOS_CRM[entidade]["list"]
        nome_ferramenta = {
            "lead": "listar_leads",
            "negocio": "listar_negocios",
            "contato": "listar_contatos",
            "empresa": "listar_empresas",
        }[entidade]

        @mcp.tool(
            name=nome_ferramenta,
            description=PREFIXO_CONTA
            + f"Lista {NOMES[entidade]} do CRM Bitrix24 da conta indicada, com paginação automática. "
            "Use para obter registros detalhados; para apenas quantidades, prefira 'contar'. "
            "Aceita filtro no formato Bitrix, seleção de campos, ordenação e período "
            "(data_inicio/data_fim sobre DATE_CREATE ou DATE_MODIFY). Retorna os registros e o "
            "total informado pelo Bitrix; avisa quando o resultado foi truncado pelo limite. "
            "Quando ASSIGNED_BY_ID vem no resultado, acrescenta ASSIGNED_BY_NOME (nome do responsável).",
            annotations=SOMENTE_LEITURA,
        )
        async def listar(
            conta: ParamConta = None,
            filtro: ParamFiltro = None,
            campos: ParamCampos = None,
            ordenacao: ParamOrdenacao = None,
            data_inicio: ParamDataInicio = None,
            data_fim: ParamDataFim = None,
            campo_data: ParamCampoData = "DATE_CREATE",
            limite: ParamLimite = None,
        ) -> dict[str, Any]:
            async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
                params: dict[str, Any] = {
                    "filter": aplicar_periodo(filtro, campo_data, data_inicio, data_fim),
                }
                select = reg.sanitizador.filtrar_select(campos)
                if select:
                    params["select"] = select
                ordem = validar_ordenacao(ordenacao)
                if ordem:
                    params["order"] = ordem
                res = await cli.listar(metodo, params, limite=limite, campo_id="ID")
                await anexar_nomes_responsaveis(cli, res.registros)
                return montar_lista(reg, res, limite)

            return await executar(reg, conta, acao, ferramenta=nome_ferramenta)

    def criar_obter(entidade: str) -> None:
        metodo = METODOS_CRM[entidade]["get"]
        nome_ferramenta = {
            "lead": "obter_lead",
            "negocio": "obter_negocio",
            "contato": "obter_contato",
            "empresa": "obter_empresa",
        }[entidade]
        singular = {"lead": "um lead", "negocio": "um negócio (deal)", "contato": "um contato", "empresa": "uma empresa"}

        @mcp.tool(
            name=nome_ferramenta,
            description=PREFIXO_CONTA
            + f"Obtém todos os campos de {singular[entidade]} pelo ID, na conta indicada. "
            "IDs só valem dentro da própria conta. Inclui ASSIGNED_BY_NOME (nome do responsável).",
            annotations=SOMENTE_LEITURA,
        )
        async def obter(id: ParamId, conta: ParamConta = None) -> dict[str, Any]:  # noqa: A002
            async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
                registro = await cli.obter(metodo, {"id": id})
                await anexar_nomes_responsaveis(cli, [registro])
                return {"registro": registro}

            return await executar(reg, conta, acao, ferramenta=nome_ferramenta)

    for ent in METODOS_CRM:
        criar_listar(ent)
        criar_obter(ent)

    @mcp.tool(
        description=PREFIXO_CONTA
        + "Lista os campos de uma entidade (código, título amigável, tipo, se é múltiplo, opções de "
        "listas). Essencial para descobrir campos personalizados UF_CRM_* e seus nomes legíveis antes "
        "de filtrar ou selecionar. Campos marcados como 'oculto' são removidos das respostas pelo servidor.",
        annotations=SOMENTE_LEITURA,
    )
    async def listar_campos(
        entidade: Annotated[EntidadeCampos, Field(description="Entidade: lead, negocio, contato, empresa ou smart_process.")],
        conta: ParamConta = None,
        entity_type_id: ParamEntityTypeId = None,
    ) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            if entidade == "smart_process":
                if not entity_type_id:
                    raise ValueError("Para entidade='smart_process' informe entity_type_id (veja listar_smart_processes).")
                campos = await cli.obter(METODO_ITEM_FIELDS, {"entityTypeId": entity_type_id}, chave="fields")
            else:
                campos = await cli.obter(METODOS_CRM[entidade]["fields"], {})
            campos = campos or {}
            lista = [
                resumir_campo(cod, info if isinstance(info, dict) else {}, reg.sanitizador.eh_oculto(cod))
                for cod, info in campos.items()
            ]
            return {"entidade": entidade, "quantidade": len(lista), "campos": lista}

        return await executar(reg, conta, acao, ferramenta="listar_campos")

    @mcp.tool(
        description=PREFIXO_CONTA
        + "Retorna apenas a QUANTIDADE de registros que atendem ao filtro, sem baixá-los (usa o total "
        "da primeira página). Ideal para perguntas do tipo 'quantos leads entraram este mês' ou 'quantas chamadas recebemos na semana' (entidade='chamada'; filtro com campos de voximplant, ex.: {\"CALL_TYPE\": 2, \"CALL_FAILED_CODE\": \"304\"} = recebidas perdidas). "
        "Aceita conta='todas' para rodar em todas as contas e comparar os totais lado a lado.",
        annotations=SOMENTE_LEITURA,
    )
    async def contar(
        entidade: Annotated[
            EntidadeContar,
            Field(description="lead, negocio, contato, empresa, smart_process, atividade, chamada (telefonia) ou usuario."),
        ],
        conta: ParamConta = None,
        filtro: ParamFiltro = None,
        entity_type_id: ParamEntityTypeId = None,
        data_inicio: ParamDataInicio = None,
        data_fim: ParamDataFim = None,
        campo_data: ParamCampoData = "DATE_CREATE",
    ) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            filtro_final = dict(filtro or {})
            if data_inicio or data_fim:
                filtro_final = aplicar_periodo(
                    filtro_final, campo_data_real(entidade, campo_data), data_inicio, data_fim
                )
            if entidade in METODOS_CRM:
                total = await cli.contar(METODOS_CRM[entidade]["list"], {"filter": filtro_final, "select": ["ID"]})
            elif entidade == "smart_process":
                if not entity_type_id:
                    raise ValueError("Para entidade='smart_process' informe entity_type_id.")
                total = await cli.contar(
                    METODO_ITEM_LIST, {"entityTypeId": entity_type_id, "filter": filtro_final, "select": ["id"]}
                )
            elif entidade == "atividade":
                total = await cli.contar(METODO_ACTIVITY_LIST, {"filter": filtro_final, "select": ["ID"]})
            elif entidade == "chamada":
                total = await cli.contar(METODO_CALL_STATS, {"FILTER": filtro_final})
            else:  # usuario
                total = await cli.contar(METODO_USER_GET, {"filter": filtro_final})
            return {"entidade": entidade, "filtro_aplicado": filtro_final, "total": total}

        resposta = await executar(reg, conta, acao, ferramenta="contar")
        if "resultados" in resposta:
            totais = [r["total"] for r in resposta["resultados"] if "total" in r]
            resposta["total_geral"] = sum(totais)
        return resposta
