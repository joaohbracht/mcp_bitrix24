"""Histórico de etapas (evolução no funil) de leads e negócios.

Método: crm.stagehistory.list (somente leitura, na allowlist). Cada evento registra a
criação do registro numa etapa, a mudança para outra etapa ou a troca de funil.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from bitrix24_mcp.client import TAMANHO_PAGINA, BitrixClient
from bitrix24_mcp.config import Conta
from bitrix24_mcp.registry import RegistroContas
from bitrix24_mcp.tools._base import (
    PREFIXO_CONTA,
    SOMENTE_LEITURA,
    ParamConta,
    ParamDataFim,
    ParamDataInicio,
    ParamLimite,
    aplicar_periodo,
    executar,
)

METODO_HISTORICO = "crm.stagehistory.list"
METODO_STATUS = "crm.status.list"
ENTITY_TYPE_ID = {"lead": 1, "negocio": 2}
# Teto de eventos lidos para a agregação (cada requisição traz 50).
MAX_EVENTOS = 5000
MAX_IDS_FILTRO = 50

TIPOS_EVENTO = {"1": "criacao", "2": "mudanca", "3": "mudanca_final", "5": "mudanca_funil"}
TIPO_CODIGO = {v: int(k) for k, v in TIPOS_EVENTO.items()}
SEMANTICAS = {"P": "em_andamento", "S": "ganho", "F": "perdido"}

EntidadeHistorico = Literal["lead", "negocio"]


def _como_dict(valor: Any) -> dict[str, Any]:
    return dict(valor) if isinstance(valor, Mapping) else {}


def _lista(valor: Any) -> list[Any]:
    if isinstance(valor, Mapping):
        return list(valor.values())
    return list(valor or [])


def _entity_id_status(entidade: str, funil: Any) -> str:
    if entidade == "lead":
        return "STATUS"
    return "DEAL_STAGE" if str(funil or "0") in ("", "0") else f"DEAL_STAGE_{funil}"


def normalizar_evento(entidade: str, e: Mapping[str, Any], nomes: Mapping[tuple[str, str], str]) -> dict[str, Any]:
    if entidade == "lead":
        etapa, semantica, funil = e.get("STATUS_ID"), e.get("STATUS_SEMANTIC_ID"), None
    else:
        etapa, semantica, funil = e.get("STAGE_ID"), e.get("STAGE_SEMANTIC_ID"), e.get("CATEGORY_ID")
    return {
        "id": e.get("ID"),
        "registro_id": e.get("OWNER_ID"),
        "data": e.get("CREATED_TIME"),
        "tipo": TIPOS_EVENTO.get(str(e.get("TYPE_ID")), e.get("TYPE_ID")),
        "etapa": etapa,
        "etapa_nome": nomes.get((_entity_id_status(entidade, funil), str(etapa))),
        "semantica": SEMANTICAS.get(str(semantica), semantica),
        **({"funil_id": funil} if entidade == "negocio" else {}),
    }


async def ler_eventos(
    cli: BitrixClient, entidade: str, filtro: dict[str, Any], teto: int = MAX_EVENTOS
) -> tuple[list[dict[str, Any]], bool]:
    """Lê todos os eventos do filtro (ordem de ID, técnica >ID + start=-1) até ``teto``.
    Retorna (eventos brutos, truncado)."""
    select = ["ID", "TYPE_ID", "OWNER_ID", "CREATED_TIME"]
    select += ["STATUS_ID", "STATUS_SEMANTIC_ID"] if entidade == "lead" else ["STAGE_ID", "STAGE_SEMANTIC_ID", "CATEGORY_ID"]
    eventos: list[dict[str, Any]] = []
    ultimo = 0
    while len(eventos) < teto:
        corpo = await cli.call(
            METODO_HISTORICO,
            {
                "entityTypeId": ENTITY_TYPE_ID[entidade],
                "filter": {**filtro, ">ID": ultimo},
                "order": {"ID": "ASC"},
                "select": select,
                "start": -1,
            },
        )
        itens = [dict(x) for x in _lista(_como_dict(corpo.get("result")).get("items")) if isinstance(x, Mapping)]
        eventos.extend(itens)
        if len(itens) < TAMANHO_PAGINA or itens[-1].get("ID") is None:
            return eventos[:teto], False
        ultimo = int(itens[-1]["ID"])
    return eventos[:teto], True


async def nomes_de_etapas(cli: BitrixClient) -> dict[tuple[str, str], str]:
    try:
        res = await cli.listar(METODO_STATUS, {}, limite=cli.max_registros)
    except Exception:  # nomes são um complemento; não impedem a resposta
        return {}
    return {
        (str(s.get("ENTITY_ID")), str(s.get("STATUS_ID"))): s.get("NAME")
        for s in res.registros
        if isinstance(s, Mapping)
    }


def agregar_por_etapa(eventos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Entradas em cada etapa (criação ou mudança para ela), com registros distintos."""
    grupos: dict[tuple[Any, Any], dict[str, Any]] = {}
    for e in eventos:
        if e["tipo"] not in ("criacao", "mudanca", "mudanca_final", "mudanca_funil"):
            continue
        chave = (e.get("funil_id"), e["etapa"])
        g = grupos.setdefault(
            chave,
            {
                **({"funil_id": e["funil_id"]} if "funil_id" in e else {}),
                "etapa": e["etapa"],
                "etapa_nome": e["etapa_nome"],
                "semantica": e["semantica"],
                "entradas": 0,
                "_regs": set(),
            },
        )
        g["entradas"] += 1
        g["_regs"].add(e["registro_id"])
    saida = []
    for g in sorted(grupos.values(), key=lambda x: (str(x.get("funil_id") or ""), -x["entradas"])):
        g["registros"] = len(g.pop("_regs"))
        saida.append(g)
    return saida


def registrar(mcp: MCPServer, reg: RegistroContas) -> None:
    @mcp.tool(
        description=PREFIXO_CONTA
        + "Lista o HISTÓRICO DE ETAPAS (evolução no funil) de leads ou negócios: cada criação numa etapa, "
        "mudança de etapa e troca de funil, com data. Use para saber QUANDO um registro entrou numa etapa "
        "(ex.: quantos leads foram para 'Reunião Agendada' em novembro, independentemente de quando foram "
        "criados), tempo entre etapas e retrocessos. data_inicio/data_fim filtram a DATA DO EVENTO. "
        "Sempre devolve 'por_etapa' (entradas e registros distintos por etapa, sobre até 5.000 eventos); "
        "os eventos individuais vêm até 'limite'. Filtros opcionais: registro_ids (até 50), etapa (código, "
        "ex.: 'CONVERTED', 'WON', 'C8:WON'), funil_id (negócios) e tipo de evento. "
        "tipo: criacao, mudanca, mudanca_final (para etapa de ganho/perda), mudanca_funil.",
        annotations=SOMENTE_LEITURA,
    )
    async def listar_historico_etapas(
        entidade: Annotated[EntidadeHistorico, Field(description="lead ou negocio.")],
        conta: ParamConta = None,
        data_inicio: ParamDataInicio = None,
        data_fim: ParamDataFim = None,
        registro_ids: Annotated[
            list[int] | None, Field(description="Só o histórico destes registros (até 50 IDs).")
        ] = None,
        etapa: Annotated[str | None, Field(description="Código da etapa (STATUS_ID do lead ou STAGE_ID do negócio).")] = None,
        funil_id: Annotated[int | None, Field(ge=0, description="ID do funil (só negócios).")] = None,
        tipo: Annotated[
            Literal["criacao", "mudanca", "mudanca_final", "mudanca_funil"] | None,
            Field(description="Tipo de evento."),
        ] = None,
        incluir_eventos: Annotated[bool, Field(description="Incluir a lista de eventos (até 'limite').")] = True,
        limite: ParamLimite = None,
    ) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            if registro_ids and len(registro_ids) > MAX_IDS_FILTRO:
                raise ValueError(f"Informe no máximo {MAX_IDS_FILTRO} registro_ids por chamada.")
            if funil_id is not None and entidade == "lead":
                raise ValueError("funil_id só se aplica a negócios.")
            f = aplicar_periodo(None, "CREATED_TIME", data_inicio, data_fim)
            if registro_ids:
                f["@OWNER_ID"] = list(registro_ids)
            if etapa:
                f["STATUS_ID" if entidade == "lead" else "STAGE_ID"] = etapa
            if funil_id is not None:
                f["CATEGORY_ID"] = funil_id
            if tipo:
                f["TYPE_ID"] = TIPO_CODIGO[tipo]

            brutos, truncado = await ler_eventos(cli, entidade, f)
            nomes = await nomes_de_etapas(cli)
            eventos = [normalizar_evento(entidade, e, nomes) for e in brutos]
            teto = min(limite or reg.config.max_registros, reg.config.max_registros)
            resposta: dict[str, Any] = {
                "entidade": entidade,
                "filtro_aplicado": f,
                "total_eventos": len(eventos),
                "por_tipo": dict(Counter(e["tipo"] for e in eventos)),
                "registros_distintos": len({e["registro_id"] for e in eventos}),
                "por_etapa": agregar_por_etapa(eventos),
            }
            if incluir_eventos:
                resposta["eventos"] = eventos[:teto]
            avisos = []
            if truncado:
                avisos.append(f"Histórico truncado em {MAX_EVENTOS} eventos; reduza o período.")
            if incluir_eventos and len(eventos) > teto:
                avisos.append(
                    f"Eventos individuais limitados a {teto} de {len(eventos)}; 'por_etapa' considera todos."
                )
            if avisos:
                resposta["aviso"] = " ".join(avisos)
            return resposta

        return await executar(reg, conta, acao, ferramenta="listar_historico_etapas")
