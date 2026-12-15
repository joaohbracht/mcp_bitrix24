"""Ferramentas conversacionais: Canais Abertos (WhatsApp etc.), chamadas e timeline.

Métodos (todos somente leitura e na allowlist):
- imopenlines.config.list.get       canais abertos configurados
- imopenlines.v2.Session.list       atendimentos (sessões) por período/canal/operador/origem
- imopenlines.session.history.get   mensagens de um atendimento
- imopenlines.crm.chat.get          chats de canal aberto vinculados a um registro do CRM
- voximplant.statistic.get          histórico de chamadas telefônicas
- crm.activity.call.getTranscript   transcrição de uma chamada (atividade do CRM)
- crm.timeline.comment.list         comentários da timeline de um registro
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from bitrix24_mcp.client import BitrixClient, ResultadoLista
from bitrix24_mcp.config import Conta
from bitrix24_mcp.fuso import fuso_padrao
from bitrix24_mcp.registry import RegistroContas
from bitrix24_mcp.tools._base import (
    PREFIXO_CONTA,
    SOMENTE_LEITURA,
    ParamConta,
    ParamDataFim,
    ParamDataInicio,
    ParamFiltro,
    ParamLimite,
    aplicar_periodo,
    executar,
    montar_lista,
)

METODO_CANAIS = "imopenlines.config.list.get"
METODO_SESSOES = "imopenlines.v2.Session.list"
METODO_HISTORICO = "imopenlines.session.history.get"
METODO_CHATS_CRM = "imopenlines.crm.chat.get"
METODO_CHAMADAS = "voximplant.statistic.get"
METODO_TRANSCRICAO = "crm.activity.call.getTranscript"
METODO_COMENTARIOS = "crm.timeline.comment.list"

LIMITE_PAGINA_SESSOES = 200
OFFSET_MAX_SESSOES = 10000
LIMITE_PAGINA_HISTORICO = 200
MAX_DIAS_PERIODO = 366

ENTIDADE_CRM_TIPO = {"lead": "lead", "negocio": "deal", "contato": "contact", "empresa": "company"}
EntidadeCrm = Literal["lead", "negocio", "contato", "empresa"]
ParamEntidadeCrm = Annotated[EntidadeCrm, Field(description="Tipo do registro do CRM: lead, negocio, contato ou empresa.")]
ParamIdRegistro = Annotated[int, Field(ge=1, description="ID do registro do CRM nesta conta.")]

TIPOS_CHAMADA = {"1": "saida", "2": "entrada", "3": "entrada_redirecionada", "4": "retorno_callback", "5": "informativa"}
TIPO_CHAMADA_CODIGO = {v: int(k) for k, v in TIPOS_CHAMADA.items()}
RESULTADOS_CHAMADA = {
    "200": "atendida",
    "304": "perdida",
    "603": "recusada",
    "603-S": "cancelada",
    "486": "ocupado",
    "480": "indisponivel",
    "404": "numero_invalido",
    "403": "proibida",
    "484": "destino_indisponivel",
    "503": "destino_indisponivel",
    "402": "saldo_insuficiente",
    "423": "bloqueada",
}

_RE_BR = re.compile(r"\[br\]", re.IGNORECASE)


# ----------------------------------------------------------------- utilitários
def _periodo_sessoes(data_inicio: str, data_fim: str) -> tuple[str, str]:
    def parse(valor: str, nome: str, fim: bool) -> datetime:
        texto = valor.strip()
        try:
            if len(texto) == 10:
                d = date.fromisoformat(texto)
                return datetime(d.year, d.month, d.day, *((23, 59, 59) if fim else (0, 0, 0)), tzinfo=fuso_padrao())
            dt = datetime.fromisoformat(texto)
            return dt if dt.tzinfo else dt.replace(tzinfo=fuso_padrao())
        except ValueError:
            raise ValueError(f"{nome} inválida: '{valor}'. Use AAAA-MM-DD ou ISO 8601.") from None

    inicio = parse(data_inicio, "data_inicio", False)
    fim = parse(data_fim, "data_fim", True)
    if fim < inicio:
        raise ValueError("data_fim é anterior a data_inicio.")
    if (fim.replace(tzinfo=None) - inicio.replace(tzinfo=None)).days > MAX_DIAS_PERIODO:
        raise ValueError(f"O período máximo para atendimentos é de {MAX_DIAS_PERIODO} dias; divida a consulta.")
    return inicio.isoformat(), fim.isoformat()


def _como_dict(valor: Any) -> dict[str, Any]:
    return dict(valor) if isinstance(valor, dict) else {}


def _limpar_texto(reg: RegistroContas, texto: Any) -> Any:
    if isinstance(texto, str):
        texto = _RE_BR.sub("\n", texto)
    return reg.texto(texto)


def resumir_sessao(s: dict[str, Any]) -> dict[str, Any]:
    return {
        "sessao_id": s.get("id"),
        "chat_id": s.get("chatId"),
        "canal_id": s.get("configId"),
        "origem": s.get("source"),
        "operador_id": s.get("operatorId"),
        "cliente_id": s.get("userId"),
        "status": s.get("status"),
        "motivo_encerramento": s.get("closeReason"),
        "criada_em": s.get("dateCreate"),
        "primeira_resposta_em": s.get("dateFirstAnswer"),
        "encerrada_em": s.get("dateClose"),
        "espera_resposta_seg": s.get("waitAnswer"),
        "duracao_seg": s.get("waitClose"),
        "transferencias": s.get("queueTransfers"),
        "avaliacao_cliente": s.get("vote"),
        "avaliacao_supervisor": s.get("voteHead"),
        "crm_tipo": s.get("crmEntityType"),
        "crm_id": s.get("crmEntityId"),
        "qtd_mensagens": s.get("messageCount"),
    }


def resumir_chamada(c: dict[str, Any], ocultar_telefone: bool) -> dict[str, Any]:
    codigo = str(c.get("CALL_FAILED_CODE") or "")
    saida = {
        "id": c.get("ID"),
        "inicio": c.get("CALL_START_DATE"),
        "tipo": TIPOS_CHAMADA.get(str(c.get("CALL_TYPE") or ""), c.get("CALL_TYPE")),
        "resultado": RESULTADOS_CHAMADA.get(codigo, codigo or None),
        "motivo_falha": c.get("CALL_FAILED_REASON") if codigo and codigo != "200" else None,
        "duracao_seg": c.get("CALL_DURATION"),
        "operador_id": c.get("PORTAL_USER_ID"),
        "numero_portal": c.get("PORTAL_NUMBER"),
        "crm_tipo": c.get("CRM_ENTITY_TYPE"),
        "crm_id": c.get("CRM_ENTITY_ID"),
        "atividade_crm_id": c.get("CRM_ACTIVITY_ID"),
        "tem_gravacao": bool(c.get("CALL_RECORD_URL") or c.get("RECORD_FILE_ID")),
        "transcricao_disponivel": bool(c.get("TRANSCRIPT_ID")) and str(c.get("TRANSCRIPT_PENDING") or "N") != "Y",
        "avaliacao": c.get("CALL_VOTE"),
        "comentario": c.get("COMMENT"),
    }
    if not ocultar_telefone:
        saida["telefone"] = c.get("PHONE_NUMBER")
    return saida


def montar_mensagens(reg: RegistroContas, paginas: list[dict[str, Any]], incluir_sistema: bool) -> tuple[list, dict]:
    usuarios: dict[str, dict[str, Any]] = {}
    arquivos: dict[str, dict[str, Any]] = {}
    mensagens: dict[str, dict[str, Any]] = {}
    for p in paginas:
        usuarios.update({str(k): v for k, v in _como_dict(p.get("users")).items() if isinstance(v, dict)})
        arquivos.update({str(k): v for k, v in _como_dict(p.get("files")).items() if isinstance(v, dict)})
        msgs = p.get("message")
        itens = msgs.values() if isinstance(msgs, dict) else (msgs or [])
        for m in itens:
            if isinstance(m, dict) and m.get("id") is not None:
                mensagens[str(m["id"])] = m

    def lado(remetente: str) -> str:
        if remetente in ("", "0"):
            return "sistema"
        u = usuarios.get(remetente, {})
        if u.get("connector"):
            return "cliente"
        if u.get("bot"):
            return "bot"
        return "operador"

    saida = []
    for m in sorted(mensagens.values(), key=lambda m: (str(m.get("date") or ""), int(m.get("id") or 0))):
        remetente = str(m.get("senderid") if m.get("senderid") is not None else m.get("senderId") or "0")
        quem = lado(remetente)
        if quem == "sistema" and not incluir_sistema:
            continue
        item: dict[str, Any] = {
            "id": m.get("id"),
            "data": m.get("date"),
            "lado": quem,
            "autor": (usuarios.get(remetente) or {}).get("name") if quem != "sistema" else None,
            "texto": _limpar_texto(reg, m.get("text")),
        }
        ids_arquivos = _como_dict(m.get("params")).get("FILE_ID") or []
        if ids_arquivos:
            item["arquivos"] = [
                {"nome": (arquivos.get(str(i)) or {}).get("name"), "tipo": (arquivos.get(str(i)) or {}).get("type")}
                for i in ids_arquivos
            ]
        saida.append(item)

    participantes = {
        uid: {"nome": u.get("name"), "lado": "cliente" if u.get("connector") else ("bot" if u.get("bot") else "operador")}
        for uid, u in usuarios.items()
    }
    return saida, participantes


# ----------------------------------------------------------------- ferramentas
def registrar(mcp: MCPServer, reg: RegistroContas) -> None:
    @mcp.tool(
        description=PREFIXO_CONTA
        + "Lista os Canais Abertos (Open Channels) configurados no portal — por onde chegam conversas de "
        "WhatsApp, Instagram, chat do site etc. Retorna o id do canal (use como canal_id em "
        "listar_atendimentos), nome e se está ativo.",
        annotations=SOMENTE_LEITURA,
    )
    async def listar_canais_abertos(conta: ParamConta = None) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            itens = await cli.obter(METODO_CANAIS, {})
            canais = [
                {
                    "canal_id": c.get("ID"),
                    "nome": c.get("LINE_NAME"),
                    "ativo": str(c.get("ACTIVE", "")).upper() == "Y",
                    "integra_crm": str(c.get("CRM", "")).upper() == "Y",
                }
                for c in (itens or [])
                if isinstance(c, dict)
            ]
            return {"quantidade": len(canais), "canais": canais}

        return await executar(reg, conta, acao, ferramenta="listar_canais_abertos")

    @mcp.tool(
        description=PREFIXO_CONTA
        + "Lista ATENDIMENTOS (sessões de conversa) dos Canais Abertos — WhatsApp e outros — num período "
        "(máx. 366 dias), com filtros por canal, operador, origem e status. Traz datas, tempo de primeira "
        "resposta, motivo de encerramento, avaliação, vínculo com o CRM e quantidade de mensagens. "
        "Para ler as mensagens de um atendimento use obter_conversa(sessao_id). O campo 'origem' é o código "
        "do conector (ex.: o conector de WhatsApp do portal); liste sem filtro primeiro para descobrir os códigos.",
        annotations=SOMENTE_LEITURA,
    )
    async def listar_atendimentos(
        data_inicio: Annotated[str, Field(description="Início do período (criação do atendimento), AAAA-MM-DD ou ISO 8601.")],
        data_fim: Annotated[str, Field(description="Fim do período (inclusivo), AAAA-MM-DD ou ISO 8601.")],
        conta: ParamConta = None,
        canal_id: Annotated[int | None, Field(ge=1, description="ID do canal aberto (veja listar_canais_abertos).")] = None,
        operador_id: Annotated[int | None, Field(ge=1, description="ID do usuário operador.")] = None,
        origem: Annotated[str | None, Field(description="Código do conector/origem (campo 'origem' das respostas).")] = None,
        status: Annotated[
            Literal["new", "answered", "closed", "spam", "paused"] | None,
            Field(description="new=novo, answered=respondido, closed=encerrado, spam, paused=pausado."),
        ] = None,
        somente_com_crm: Annotated[bool | None, Field(description="true = só atendimentos vinculados ao CRM.")] = None,
        ordem: Annotated[Literal["asc", "desc"], Field(description="Ordem por data de criação.")] = "desc",
        limite: ParamLimite = None,
    ) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            inicio, fim = _periodo_sessoes(data_inicio, data_fim)
            base: dict[str, Any] = {
                "dateCreateFrom": inicio,
                "dateCreateTo": fim,
                "order": "dateCreate",
                "orderDirection": ordem,
            }
            if canal_id:
                base["configId"] = canal_id
            if operador_id:
                base["operatorId"] = operador_id
            if origem:
                base["source"] = origem
            if status:
                base["status"] = status
            if somente_com_crm is not None:
                base["hasCrm"] = bool(somente_com_crm)

            teto = min(limite or reg.config.max_registros, reg.config.max_registros)
            sessoes: list[dict[str, Any]] = []
            offset, mais = 0, True
            while mais and len(sessoes) < teto and offset <= OFFSET_MAX_SESSOES:
                lote = min(LIMITE_PAGINA_SESSOES, teto - len(sessoes))
                resultado = await cli.obter(METODO_SESSOES, {**base, "limit": lote, "offset": offset})
                resultado = _como_dict(resultado)
                pagina = [s for s in (resultado.get("sessions") or []) if isinstance(s, dict)]
                sessoes.extend(pagina)
                mais = bool(resultado.get("hasNextPage")) and bool(pagina)
                offset += len(pagina)

            resposta = montar_lista(reg, ResultadoLista([resumir_sessao(s) for s in sessoes[:teto]], None), limite)
            resposta.pop("aviso", None)
            resposta.pop("total", None)
            if mais:
                resposta["aviso"] = (
                    f"Há mais atendimentos além dos {len(sessoes[:teto])} retornados (o Bitrix não informa o total). "
                    "Reduza o período ou adicione filtros."
                )
            return {"periodo": {"inicio": inicio, "fim": fim}, **resposta}

        return await executar(reg, conta, acao, ferramenta="listar_atendimentos")

    @mcp.tool(
        description=PREFIXO_CONTA
        + "Obtém as MENSAGENS de uma conversa de Canal Aberto (ex.: WhatsApp), em ordem cronológica, "
        "indicando o lado (cliente, operador, bot, sistema), autor, data, texto e anexos. Informe sessao_id "
        "(de listar_atendimentos) para um atendimento específico, ou chat_id (de listar_conversas_do_registro) "
        "para o atendimento mais recente daquele chat. E-mails, CPFs e telefones no texto podem vir mascarados "
        "pela política do servidor.",
        annotations=SOMENTE_LEITURA,
    )
    async def obter_conversa(
        conta: ParamConta = None,
        sessao_id: Annotated[int | None, Field(ge=1, description="ID do atendimento (sessão).")] = None,
        chat_id: Annotated[int | None, Field(ge=1, description="ID do chat do canal aberto.")] = None,
        incluir_mensagens_sistema: Annotated[
            bool, Field(description="Incluir mensagens automáticas do sistema (transferências, formulários...).")
        ] = False,
        limite: Annotated[int | None, Field(ge=1, description="Máximo de mensagens (teto MAX_REGISTROS).")] = None,
    ) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            if not sessao_id and not chat_id:
                raise ValueError("Informe sessao_id ou chat_id.")
            base: dict[str, Any] = {}
            if sessao_id:
                base["SESSION_ID"] = sessao_id
            if chat_id:
                base["CHAT_ID"] = chat_id
            teto = min(limite or reg.config.max_registros, reg.config.max_registros)
            paginas: list[dict[str, Any]] = []
            total_bruto = 0
            cursor: dict[str, Any] = {}
            mais = True
            while mais and total_bruto < teto:
                resultado = _como_dict(
                    await cli.obter(METODO_HISTORICO, {**base, **cursor, "LIMIT": min(LIMITE_PAGINA_HISTORICO, teto - total_bruto)})
                )
                paginas.append(resultado)
                msgs = resultado.get("message")
                qtd = len(msgs) if isinstance(msgs, (dict, list)) else 0
                total_bruto += qtd
                proximo = {"LAST_ID": resultado.get("nextId"), "LAST_DATE": resultado.get("nextDate")}
                mais = bool(resultado.get("hasNextPage")) and qtd > 0 and proximo != cursor and proximo["LAST_ID"]
                cursor = proximo
            mensagens, participantes = montar_mensagens(reg, paginas, incluir_mensagens_sistema)
            primeira = paginas[0] if paginas else {}
            resposta: dict[str, Any] = {
                "sessao_id": primeira.get("sessionId") or sessao_id,
                "chat_id": primeira.get("chatId") or chat_id,
                "participantes": participantes,
                "qtd_mensagens": len(mensagens),
                "mensagens": mensagens,
            }
            if mais:
                resposta["aviso"] = f"Conversa truncada em {teto} mensagens; há mensagens anteriores não retornadas."
            return resposta

        return await executar(reg, conta, acao, ferramenta="obter_conversa")

    @mcp.tool(
        description=PREFIXO_CONTA
        + "Lista as conversas de Canais Abertos (WhatsApp, chat etc.) vinculadas a um lead, negócio, contato "
        "ou empresa. Retorna chat_id e o canal/conector. Depois use obter_conversa(chat_id=...) para ler as "
        "mensagens do atendimento mais recente.",
        annotations=SOMENTE_LEITURA,
    )
    async def listar_conversas_do_registro(
        entidade: ParamEntidadeCrm,
        id: ParamIdRegistro,  # noqa: A002
        conta: ParamConta = None,
        somente_ativas: Annotated[bool, Field(description="true = só conversas em andamento.")] = False,
    ) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            itens = await cli.obter(
                METODO_CHATS_CRM,
                {"CRM_ENTITY_TYPE": ENTIDADE_CRM_TIPO[entidade], "CRM_ENTITY": id, "ACTIVE_ONLY": "Y" if somente_ativas else "N"},
            )
            chats = [
                {"chat_id": c.get("CHAT_ID"), "conector": c.get("CONNECTOR_ID"), "canal": c.get("CONNECTOR_TITLE")}
                for c in (itens or [])
                if isinstance(c, dict)
            ]
            return {"entidade": entidade, "id": id, "quantidade": len(chats), "conversas": chats}

        return await executar(reg, conta, acao, ferramenta="listar_conversas_do_registro")

    @mcp.tool(
        description=PREFIXO_CONTA
        + "Lista CHAMADAS TELEFÔNICAS (histórico da telefonia) com paginação automática: data, tipo "
        "(entrada/saída...), resultado (atendida, perdida, ocupado...), duração, operador, vínculo com o CRM, "
        "se há gravação e se há transcrição (use obter_transcricao_chamada com atividade_crm_id). "
        'Filtro extra no formato voximplant, ex.: {"CRM_ENTITY_TYPE": "LEAD", "CRM_ENTITY_ID": 10}, '
        '{">CALL_DURATION": 60}, {"CALL_FAILED_CODE": "304"} (perdidas).',
        annotations=SOMENTE_LEITURA,
    )
    async def listar_chamadas(
        conta: ParamConta = None,
        data_inicio: ParamDataInicio = None,
        data_fim: ParamDataFim = None,
        tipo: Annotated[
            Literal["saida", "entrada", "entrada_redirecionada", "retorno_callback", "informativa"] | None,
            Field(description="Tipo da chamada."),
        ] = None,
        operador_id: Annotated[int | None, Field(ge=1, description="ID do usuário que atendeu/fez a chamada.")] = None,
        filtro: ParamFiltro = None,
        ordem: Annotated[Literal["ASC", "DESC"], Field(description="Ordem por data de início.")] = "DESC",
        limite: ParamLimite = None,
    ) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            f = aplicar_periodo(filtro, "CALL_START_DATE", data_inicio, data_fim)
            if tipo:
                f["CALL_TYPE"] = TIPO_CHAMADA_CODIGO[tipo]
            if operador_id:
                f["PORTAL_USER_ID"] = operador_id
            params = {"FILTER": f, "SORT": "CALL_START_DATE", "ORDER": ordem}
            res = await cli.listar(METODO_CHAMADAS, params, limite=limite)
            ocultar = reg.sanitizador.eh_oculto("PHONE") or reg.sanitizador.eh_oculto("PHONE_NUMBER")
            res.registros = [resumir_chamada(c, ocultar) for c in res.registros if isinstance(c, dict)]
            return montar_lista(reg, res, limite)

        return await executar(reg, conta, acao, ferramenta="listar_chamadas")

    @mcp.tool(
        description=PREFIXO_CONTA
        + "Obtém a TRANSCRIÇÃO de uma chamada telefônica a partir do ID da atividade de chamada no CRM "
        "(atividade_crm_id de listar_chamadas, ou ID de atividade com TYPE_ID=2). Retorna vazio se a "
        "transcrição não existir ou ainda estiver em processamento. Dados pessoais no texto podem vir mascarados.",
        annotations=SOMENTE_LEITURA,
    )
    async def obter_transcricao_chamada(
        atividade_id: Annotated[int, Field(ge=1, description="ID da atividade de chamada no CRM.")],
        conta: ParamConta = None,
    ) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            resultado = await cli.obter(METODO_TRANSCRICAO, {"activityId": atividade_id})
            texto = resultado.get("transcription") if isinstance(resultado, dict) else None
            resposta: dict[str, Any] = {"atividade_id": atividade_id, "transcricao": _limpar_texto(reg, texto)}
            if not texto:
                resposta["aviso"] = "Transcrição indisponível (não gerada, em processamento ou recurso desativado)."
            return resposta

        return await executar(reg, conta, acao, ferramenta="obter_transcricao_chamada")

    @mcp.tool(
        description=PREFIXO_CONTA
        + "Lista os COMENTÁRIOS da timeline de um lead, negócio, contato ou empresa (anotações de usuários "
        "e, em algumas integrações, registros de mensagens). Mais recentes primeiro.",
        annotations=SOMENTE_LEITURA,
    )
    async def listar_comentarios_timeline(
        entidade: ParamEntidadeCrm,
        id: ParamIdRegistro,  # noqa: A002
        conta: ParamConta = None,
        limite: ParamLimite = None,
    ) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            params = {
                "filter": {"ENTITY_ID": id, "ENTITY_TYPE": ENTIDADE_CRM_TIPO[entidade]},
                "select": ["ID", "CREATED", "AUTHOR_ID", "COMMENT"],
                "order": {"CREATED": "DESC"},
            }
            res = await cli.listar(METODO_COMENTARIOS, params, limite=limite)
            res.registros = [
                {
                    "id": c.get("ID"),
                    "criado_em": c.get("CREATED"),
                    "autor_id": c.get("AUTHOR_ID"),
                    "comentario": _limpar_texto(reg, c.get("COMMENT")),
                }
                for c in res.registros
                if isinstance(c, dict)
            ]
            return {"entidade": entidade, "id": id, **montar_lista(reg, res, limite)}

        return await executar(reg, conta, acao, ferramenta="listar_comentarios_timeline")
