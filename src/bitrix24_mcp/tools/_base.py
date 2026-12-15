"""Utilitários comuns às ferramentas MCP."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from typing import Annotated, Any

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from bitrix24_mcp.allowlist import MetodoNaoPermitidoError
from bitrix24_mcp.client import BitrixClient, BitrixError, ResultadoLista
from bitrix24_mcp.config import Conta
from bitrix24_mcp.fuso import fuso_padrao
from bitrix24_mcp.registry import ContaInvalidaError, RegistroContas

logger = logging.getLogger(__name__)

PREFIXO_CONTA = (
    "Requer `conta`. Se o usuário não indicou claramente qual conta Bitrix24 usar, "
    "PERGUNTE antes de chamar — nunca escolha uma conta por conta própria.\n\n"
)

# Únicas ferramentas que aceitam conta="todas".
FERRAMENTAS_ACEITAM_TODAS: frozenset[str] = frozenset({"contar", "listar_funis_e_etapas"})

SOMENTE_LEITURA = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True)

# O schema final de `conta` (enum + obrigatório) é aplicado em server.ajustar_schema_conta.
# Aqui aceita-se None/qualquer texto para que a validação (com mensagem amigável listando
# as contas) seja feita pelo próprio servidor, sem nenhuma requisição ao Bitrix.
ParamConta = Annotated[str | None, Field(description="Alias da conta Bitrix24 (veja listar_contas).")]
ParamFiltro = Annotated[
    dict[str, Any] | None,
    Field(
        description=(
            "Filtro no formato do Bitrix24, com operador como prefixo da chave. Ex.: "
            '{"STATUS_ID": "NEW", ">=OPPORTUNITY": 1000, "ASSIGNED_BY_ID": 12, "%TITLE": "texto"}.'
        )
    ),
]
ParamCampos = Annotated[
    list[str] | None,
    Field(description='Campos a retornar (select). Ex.: ["ID", "TITLE", "UF_CRM_123"]. Use listar_campos para descobrir códigos.'),
]
ParamOrdenacao = Annotated[
    dict[str, str] | None,
    Field(description='Ordenação: {"CAMPO": "ASC"|"DESC"}. Ex.: {"DATE_CREATE": "DESC"}.'),
]
ParamLimite = Annotated[
    int | None,
    Field(ge=1, description="Máximo de registros a retornar (teto definido por MAX_REGISTROS no servidor)."),
]
ParamDataInicio = Annotated[
    str | None,
    Field(description="Data inicial inclusiva, AAAA-MM-DD ou ISO 8601 (ex.: 2026-11-01). Sem fuso, vale o fuso de referência do servidor (FUSO_HORARIO, padrão America/Sao_Paulo)."),
]
ParamDataFim = Annotated[
    str | None,
    Field(description="Data final inclusiva, AAAA-MM-DD (dia inteiro incluído) ou ISO 8601 com hora. Sem fuso, vale o fuso de referência do servidor (FUSO_HORARIO, padrão America/Sao_Paulo)."),
]


def erro_ferramenta(exc: Exception) -> ToolError:
    return ToolError(str(exc))


def _parse_data(valor: str, nome: str) -> tuple[datetime, bool]:
    """Retorna (datetime com fuso, somente_data). Sem fuso explícito, assume o fuso de referência (FUSO_HORARIO)."""
    texto = valor.strip()
    try:
        if len(texto) == 10:
            d = date.fromisoformat(texto)
            return datetime(d.year, d.month, d.day, tzinfo=fuso_padrao()), True
        dt = datetime.fromisoformat(texto)
        return (dt if dt.tzinfo else dt.replace(tzinfo=fuso_padrao())), False
    except ValueError:
        raise ValueError(f"{nome} inválida: '{valor}'. Use AAAA-MM-DD ou ISO 8601.") from None


def aplicar_periodo(
    filtro: dict[str, Any] | None, campo: str, data_inicio: str | None, data_fim: str | None
) -> dict[str, Any]:
    """Filtro de período sobre um campo de data/hora, no fuso de referência (FUSO_HORARIO)."""
    filtro = dict(filtro or {})
    if data_inicio:
        inicio, _ = _parse_data(data_inicio, "data_inicio")
        filtro[f">={campo}"] = inicio.isoformat()
    if data_fim:
        fim, somente_data = _parse_data(data_fim, "data_fim")
        if somente_data:
            # inclui o dia inteiro: < dia seguinte 00:00 (fuso de referência)
            filtro[f"<{campo}"] = (fim + timedelta(days=1)).isoformat()
        else:
            filtro[f"<={campo}"] = fim.isoformat()
    return filtro


def validar_ordenacao(ordenacao: dict[str, str] | None) -> dict[str, str] | None:
    if not ordenacao:
        return None
    saida: dict[str, str] = {}
    for campo, direcao in ordenacao.items():
        d = str(direcao).strip().upper()
        if d not in ("ASC", "DESC"):
            raise ValueError(f"Direção de ordenação inválida para {campo}: '{direcao}' (use ASC ou DESC).")
        saida[campo] = d
    return saida


def montar_lista(reg: RegistroContas, res: ResultadoLista, limite: int | None) -> dict[str, Any]:
    teto = reg.config.max_registros
    retornados = len(res.registros)
    saida: dict[str, Any] = {"total": res.total, "retornados": retornados, "registros": res.registros}
    avisos: list[str] = []
    if limite and limite > teto:
        avisos.append(f"O limite solicitado ({limite}) foi reduzido ao máximo permitido por chamada ({teto}).")
    if res.total is not None and res.total > retornados:
        avisos.append(
            f"Resposta truncada: {retornados} de {res.total} registros existentes. "
            "Refine o filtro, use 'contar' para totais ou aumente o limite (máx. "
            f"{teto} por chamada)."
        )
    elif res.total is None and retornados >= min(limite or teto, teto):
        avisos.append("Pode haver mais registros além dos retornados; refine o filtro.")
    if avisos:
        saida["aviso"] = " ".join(avisos)
    return saida


async def executar(
    reg: RegistroContas,
    conta: Any,
    acao: Callable[[BitrixClient, Conta], Awaitable[dict[str, Any]]],
    *,
    ferramenta: str,
) -> dict[str, Any]:
    """Resolve a conta (sem requisições se inválida), executa e devolve resposta
    sanitizada com o campo ``conta`` no topo."""
    permitir_todas = ferramenta in FERRAMENTAS_ACEITAM_TODAS
    try:
        contas = reg.resolver(
            conta, permitir_todas=permitir_todas, ferramentas_com_todas=tuple(sorted(FERRAMENTAS_ACEITAM_TODAS))
        )
    except ContaInvalidaError as exc:
        raise erro_ferramenta(exc) from None

    multiplas = permitir_todas and isinstance(conta, str) and conta.strip().lower() == "todas"

    async def uma(c: Conta) -> dict[str, Any]:
        cliente = reg.cliente(c.alias)
        try:
            dados = await acao(cliente, c)
        except (BitrixError, MetodoNaoPermitidoError, ValueError) as exc:
            if multiplas:
                return {"conta": c.identificacao(), "erro": str(exc)}
            raise erro_ferramenta(exc) from None
        return {"conta": c.identificacao(), **reg.sanitizador.limpar(dados)}

    if not multiplas:
        return await uma(contas[0])

    resultados = await asyncio.gather(*(uma(c) for c in contas))
    return {
        "conta": {"alias": "todas", "nome": "Todas as contas configuradas"},
        "aviso_ids": "IDs de registros, usuários e etapas NÃO são comparáveis entre contas.",
        "resultados": list(resultados),
    }
