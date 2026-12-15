"""Ferramentas de catálogos: funis/etapas, status (listas de referência) e smart processes."""

from __future__ import annotations

from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from bitrix24_mcp.allowlist import MAX_COMANDOS_BATCH
from bitrix24_mcp.client import BitrixClient, http_build_query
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

METODO_CATEGORY_LIST = "crm.category.list"
METODO_STATUS_LIST = "crm.status.list"
METODO_TYPE_LIST = "crm.type.list"
METODO_ITEM_LIST = "crm.item.list"
ENTITY_TYPE_DEAL = 2

SEMANTICAS = {"S": "ganho", "F": "perdido"}


def resumir_status(item: dict[str, Any]) -> dict[str, Any]:
    saida = {
        "codigo": item.get("STATUS_ID"),
        "nome": item.get("NAME"),
        "ordem": _int(item.get("SORT")),
    }
    semantica = item.get("SEMANTICS")
    if semantica is not None or "SEMANTICS" in item:
        saida["semantica"] = SEMANTICAS.get(str(semantica or ""), "em_andamento")
    return saida


def _int(valor: Any) -> Any:
    try:
        return int(valor)
    except (TypeError, ValueError):
        return valor


def entity_id_etapas_negocio(categoria_id: int) -> str:
    return "DEAL_STAGE" if int(categoria_id) == 0 else f"DEAL_STAGE_{int(categoria_id)}"


def registrar(mcp: MCPServer, reg: RegistroContas) -> None:
    @mcp.tool(
        description=PREFIXO_CONTA
        + "Lista os funis (pipelines/categorias) de NEGÓCIOS e as etapas de cada funil, com nomes "
        "legíveis, ordem e semântica (em_andamento, ganho, perdido). Use antes de filtrar negócios por "
        "CATEGORY_ID (id do funil) ou STAGE_ID (código da etapa, ex.: 'WON' ou 'C1:WON'). "
        "Aceita conta='todas' para comparar a estrutura de funis entre as contas.",
        annotations=SOMENTE_LEITURA,
    )
    async def listar_funis_e_etapas(conta: ParamConta = None) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            categorias = await cli.obter(METODO_CATEGORY_LIST, {"entityTypeId": ENTITY_TYPE_DEAL}, chave="categories")
            categorias = [c for c in (categorias or []) if isinstance(c, dict)]
            if not any(_int(c.get("id")) == 0 for c in categorias):
                categorias.insert(0, {"id": 0, "name": "Funil padrão", "isDefault": "Y"})

            etapas: dict[int, list[dict[str, Any]]] = {}
            for i in range(0, len(categorias), MAX_COMANDOS_BATCH):
                lote = categorias[i : i + MAX_COMANDOS_BATCH]
                comandos = {
                    f"c{_int(c.get('id'))}": METODO_STATUS_LIST
                    + "?"
                    + http_build_query(
                        {"order": {"SORT": "ASC"}, "filter": {"ENTITY_ID": entity_id_etapas_negocio(_int(c.get("id")))}}
                    )
                    for c in lote
                }
                resultado = await cli.batch(comandos)
                paginas = resultado.get("result") or {}
                for c in lote:
                    cid = _int(c.get("id"))
                    itens = paginas.get(f"c{cid}") if isinstance(paginas, dict) else None
                    etapas[cid] = [resumir_status(s) for s in (itens or []) if isinstance(s, dict)]

            funis = [
                {
                    "id": _int(c.get("id")),
                    "nome": c.get("name"),
                    "padrao": str(c.get("isDefault", "")).upper() in ("Y", "TRUE", "1"),
                    "ordem": _int(c.get("sort")),
                    "etapas": etapas.get(_int(c.get("id")), []),
                }
                for c in categorias
            ]
            return {"entidade": "negocio", "funis": funis}

        return await executar(reg, conta, acao, ferramenta="listar_funis_e_etapas")

    @mcp.tool(
        description=PREFIXO_CONTA
        + "Lista os valores de uma lista de referência do CRM (crm.status.list). Exemplos de entity_id: "
        "'STATUS' (etapas de lead), 'SOURCE' (origens), 'DEAL_STAGE' (etapas do funil padrão de negócios), "
        "'DEAL_STAGE_<id do funil>', 'DEAL_TYPE', 'INDUSTRY', 'CONTACT_TYPE', 'COMPANY_TYPE'. Use para "
        "traduzir códigos (ex.: SOURCE_ID, STATUS_ID) em nomes legíveis.",
        annotations=SOMENTE_LEITURA,
    )
    async def listar_status(
        entity_id: Annotated[str, Field(min_length=1, description="ENTITY_ID da lista, ex.: STATUS, SOURCE, DEAL_STAGE.")],
        conta: ParamConta = None,
    ) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            eid = entity_id.strip().upper()
            itens = await cli.obter(METODO_STATUS_LIST, {"order": {"SORT": "ASC"}, "filter": {"ENTITY_ID": eid}})
            valores = [resumir_status(s) for s in (itens or []) if isinstance(s, dict)]
            return {"entity_id": eid, "quantidade": len(valores), "valores": valores}

        return await executar(reg, conta, acao, ferramenta="listar_status")

    @mcp.tool(
        description=PREFIXO_CONTA
        + "Lista os smart processes (tipos de entidade personalizados do CRM) da conta, com o "
        "entity_type_id necessário para listar_itens_smart_process, listar_campos e contar.",
        annotations=SOMENTE_LEITURA,
    )
    async def listar_smart_processes(conta: ParamConta = None) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            res = await cli.listar(METODO_TYPE_LIST, {}, chave_resultado="types")
            tipos = [
                {
                    "entity_type_id": t.get("entityTypeId"),
                    "titulo": t.get("title"),
                    "id": t.get("id"),
                    "funis_habilitados": t.get("isCategoriesEnabled"),
                    "etapas_habilitadas": t.get("isStagesEnabled"),
                }
                for t in res.registros
                if isinstance(t, dict)
            ]
            return {"quantidade": len(tipos), "smart_processes": tipos}

        return await executar(reg, conta, acao, ferramenta="listar_smart_processes")

    @mcp.tool(
        description=PREFIXO_CONTA
        + "Lista itens de um smart process (crm.item.list) com paginação automática. Os campos vêm em "
        "camelCase (ex.: id, title, stageId, createdTime, ufCrm5_123); use listar_campos com "
        "entidade='smart_process' para descobrir os códigos. Filtro também usa camelCase, ex.: "
        '{">=createdTime": "2026-11-01", "stageId": "DT1036_8:NEW"}.',
        annotations=SOMENTE_LEITURA,
    )
    async def listar_itens_smart_process(
        entity_type_id: Annotated[int, Field(ge=1, description="entityTypeId do smart process (veja listar_smart_processes).")],
        conta: ParamConta = None,
        filtro: ParamFiltro = None,
        campos: ParamCampos = None,
        ordenacao: ParamOrdenacao = None,
        limite: ParamLimite = None,
    ) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            params: dict[str, Any] = {"entityTypeId": entity_type_id, "filter": dict(filtro or {})}
            select = reg.sanitizador.filtrar_select(campos)
            if select:
                params["select"] = select
            ordem = validar_ordenacao(ordenacao)
            if ordem:
                params["order"] = ordem
            res = await cli.listar(METODO_ITEM_LIST, params, limite=limite, chave_resultado="items", campo_id="id")
            return {"entity_type_id": entity_type_id, **montar_lista(reg, res, limite)}

        return await executar(reg, conta, acao, ferramenta="listar_itens_smart_process")
