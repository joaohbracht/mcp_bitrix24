"""Mensagens de WhatsApp registradas como COMENTÁRIOS na timeline do CRM.

Alguns apps de WhatsApp do Marketplace do Bitrix24 não criam atividade ao enviar uma mensagem: gravam um
comentário na timeline do registro com o texto "Mensagem enviada por WhatsApp", seguido de
De/Para/Mensagem/Enviado por/Status. Como o Bitrix24 não tem busca global de comentários,
esta ferramenta seleciona os registros (leads ou negócios), lê os comentários de cada um em
lote (batch) e agrega as mensagens por modelo (template), usuário, status e dia, cruzando com
os atendimentos de WhatsApp (Canal Aberto) do mesmo registro.

Métodos usados (todos somente leitura e na allowlist): crm.lead.list / crm.deal.list,
crm.timeline.comment.list, crm.activity.list e batch.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Mapping
from datetime import date, datetime, timezone
from difflib import SequenceMatcher
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from bitrix24_mcp.allowlist import MAX_COMANDOS_BATCH
from bitrix24_mcp.client import TAMANHO_PAGINA, BitrixClient, http_build_query
from bitrix24_mcp.config import Conta
from bitrix24_mcp.fuso import fuso_padrao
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
    aplicar_periodo,
    executar,
)

METODO_COMENTARIOS = "crm.timeline.comment.list"
METODO_ATIVIDADES = "crm.activity.list"
METODOS_REGISTROS = {"lead": "crm.lead.list", "negocio": "crm.deal.list"}
TIPO_TIMELINE = {"lead": "lead", "negocio": "deal"}
OWNER_TYPE_ID = {"lead": 1, "negocio": 2}
PROVIDER_ATENDIMENTO = "IMOPENLINES_SESSION"

MAX_TEXTO_MODELO = 600
# Mínimo para ordenação de datas ausentes (em UTC: evita overflow com fusos positivos).
_DT_MIN = datetime.min.replace(tzinfo=timezone.utc)
# Similaridade mínima (por palavras) para duas mensagens serem o mesmo modelo/template.
LIMIAR_SIMILARIDADE = 0.8

EntidadeMensagens = Literal["lead", "negocio"]

# ----------------------------------------------------------------- interpretação do comentário
_RE_MARCADOR = re.compile(r"Mensagem\s+(enviada|recebida)\s+(?:por|pelo|via)\s+WhatsApp", re.IGNORECASE)
_RE_IMG = re.compile(r"\[img\].*?\[/img\]", re.IGNORECASE | re.DOTALL)
_RE_MENSAGEM = re.compile(
    r"Mensagem:\s*(.*?)(?=\n\s*\n\s*(?:Enviad[oa] por|Recebid[oa] por|Status)\s*:|\Z)", re.IGNORECASE | re.DOTALL
)
_RE_AUTOR = re.compile(
    r"(?:Enviad[oa]|Recebid[oa]) por:\s*(?:\[url=[^\]]*?/user/(\d+)/?\])?\s*([^\[\n]*)", re.IGNORECASE
)
_RE_STATUS = re.compile(r"^\s*Status:\s*([^\n]+?)\s*$", re.IGNORECASE | re.MULTILINE)
_RE_TAGS = re.compile(
    r"\[/?(?:b|i|u|s|p|br|url(?:=[^\]]*)?|color(?:=[^\]]*)?|size(?:=[^\]]*)?)\]|</?(?:b|i|u|p)>|<br\s*/?>",
    re.IGNORECASE,
)
_RE_SAUDACAO = re.compile(
    r"^(\s*(?:oi|olá|ola|oie|bom dia|boa tarde|boa noite)\s*,?\s+)([^\n!?,.:;]{1,40}?)(\s*[!?,.])", re.IGNORECASE
)
_RE_ESPACOS = re.compile(r"\s+")


def interpretar_comentario(texto: Any) -> dict[str, Any] | None:
    """Extrai os dados de um comentário de mensagem de WhatsApp. None se não for um."""
    if not isinstance(texto, str):
        return None
    marcador = _RE_MARCADOR.search(texto)
    if not marcador:
        return None
    corpo = _RE_IMG.sub("", texto[marcador.end() :])
    msg = _RE_MENSAGEM.search(corpo)
    autor = _RE_AUTOR.search(corpo)
    status = _RE_STATUS.findall(corpo)
    nome = _RE_TAGS.sub("", autor.group(2)).strip() if autor else ""
    return {
        "direcao": marcador.group(1).lower(),
        "texto": _RE_TAGS.sub("", msg.group(1)).strip() if msg else "",
        "usuario_id": int(autor.group(1)) if autor and autor.group(1) else None,
        "usuario_nome": nome or None,
        "status": status[-1].strip() if status else None,
    }


def normalizar_modelo(texto: str) -> tuple[str, str]:
    """Remove a personalização da saudação ("Oi, Fulano!" -> "Oi, {nome}!") para agrupar
    mensagens do mesmo template. Retorna (texto normalizado, id curto do modelo)."""
    t = (texto or "").strip()
    m = _RE_SAUDACAO.match(t)
    if m:
        nome = m.group(2).strip()
        t = f"{m.group(1)}{{nome}}{m.group(3).strip()}{t[m.end():]}"
        if len(nome) >= 3:
            t = re.sub(rf"(?<!\w){re.escape(nome)}(?!\w)", "{nome}", t)
    chave = _RE_ESPACOS.sub(" ", t).strip().lower()
    return t, hashlib.sha1(chave.encode("utf-8")).hexdigest()[:8]


def _palavras(texto: str) -> list[str]:
    return texto.lower().split()


def _parecido(a: list[str], b: list[str]) -> float:
    if not a or not b:
        return 1.0 if a == b else 0.0
    if min(len(a), len(b)) / max(len(a), len(b)) < LIMIAR_SIMILARIDADE:
        return 0.0
    sm = SequenceMatcher(None, a, b, autojunk=False)
    if sm.real_quick_ratio() < LIMIAR_SIMILARIDADE or sm.quick_ratio() < LIMIAR_SIMILARIDADE:
        return 0.0
    return sm.ratio()


def _texto_com_variaveis(texto: str, rep: list[str], membros: list[list[str]]) -> str:
    """Marca como {var} as palavras do representante que mudam em algum membro do grupo."""
    variavel = [False] * len(rep)
    for m in membros:
        if m == rep:
            continue
        for tag, i1, i2, _j1, _j2 in SequenceMatcher(None, rep, m, autojunk=False).get_opcodes():
            if tag in ("replace", "delete"):
                for i in range(i1, i2):
                    variavel[i] = True
    partes = re.split(r"(\s+)", texto.strip())
    saida: list[str] = []
    palavra = 0
    for i, parte in enumerate(partes):
        if i % 2:  # separador (espaços/quebras de linha)
            saida.append(parte)
            continue
        if palavra < len(variavel) and variavel[palavra]:
            if palavra > 0 and variavel[palavra - 1] and len(saida) >= 2:
                saida.pop()  # junta variáveis consecutivas num único {var}
            else:
                saida.append("{var}")
        else:
            saida.append(parte)
        palavra += 1
    return "".join(saida)


def agrupar_modelos(textos: list[str]) -> tuple[list[int], list[str]]:
    """Agrupa textos parecidos (mesmo template com variáveis diferentes).

    Retorna o índice do grupo de cada texto e o texto-modelo de cada grupo, com as partes
    variáveis marcadas como {var}. O representante do grupo é o primeiro texto da lista."""
    grupos: list[dict[str, Any]] = []
    atribuicao: list[int] = []
    for texto in textos:
        palavras = _palavras(texto)
        melhor, melhor_nota = -1, 0.0
        for gi, g in enumerate(grupos):
            nota = _parecido(g["rep"], palavras)
            if nota >= LIMIAR_SIMILARIDADE and nota > melhor_nota:
                melhor, melhor_nota = gi, nota
        if melhor < 0:
            grupos.append({"texto": texto, "rep": palavras, "membros": [palavras]})
            melhor = len(grupos) - 1
        else:
            grupos[melhor]["membros"].append(palavras)
        atribuicao.append(melhor)
    return atribuicao, [_texto_com_variaveis(g["texto"], g["rep"], g["membros"]) for g in grupos]


def _datahora(valor: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(valor))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=fuso_padrao())


def _dia_br(dt: datetime | None) -> str | None:
    return dt.astimezone(fuso_padrao()).date().isoformat() if dt else None


def _data_param(valor: str | None, nome: str) -> date | None:
    if not valor:
        return None
    try:
        return date.fromisoformat(valor.strip()[:10])
    except ValueError:
        raise ValueError(f"{nome} inválida: '{valor}'. Use AAAA-MM-DD.") from None


def _lista(valor: Any) -> list[Any]:
    if isinstance(valor, Mapping):
        return list(valor.values())
    return list(valor or [])


def _como_dict(valor: Any) -> dict[str, Any]:
    return dict(valor) if isinstance(valor, Mapping) else {}


# ----------------------------------------------------------------- leitura em lote
async def _listar_por_registro(
    cli: BitrixClient, metodo: str, params_de: Any, ids: list[int], prefixo: str
) -> dict[int, list[dict[str, Any]]]:
    """Executa ``metodo`` para cada registro em batches de 50 comandos. Se algum registro
    tiver mais de uma página, busca o restante com paginação normal."""
    saida: dict[int, list[dict[str, Any]]] = {}
    for i in range(0, len(ids), MAX_COMANDOS_BATCH):
        lote = ids[i : i + MAX_COMANDOS_BATCH]
        comandos = {f"{prefixo}{rid}": f"{metodo}?{http_build_query(params_de(rid))}" for rid in lote}
        resultado = await cli.batch(comandos)
        paginas = _como_dict(resultado.get("result"))
        proximos = _como_dict(resultado.get("result_next"))
        for rid in lote:
            chave = f"{prefixo}{rid}"
            itens = [x for x in _lista(paginas.get(chave)) if isinstance(x, Mapping)]
            if chave in proximos or len(itens) >= TAMANHO_PAGINA:
                completo = await cli.listar(metodo, params_de(rid), limite=cli.max_registros)
                itens = [x for x in completo.registros if isinstance(x, Mapping)]
            saida[rid] = [dict(x) for x in itens]
    return saida


def _params_comentarios(tipo: str):
    def params(rid: int) -> dict[str, Any]:
        return {
            "filter": {"ENTITY_ID": rid, "ENTITY_TYPE": tipo},
            "select": ["ID", "CREATED", "AUTHOR_ID", "COMMENT"],
            "order": {"CREATED": "ASC"},
        }

    return params


def _params_atendimentos(owner_type_id: int):
    def params(rid: int) -> dict[str, Any]:
        return {
            "filter": {"OWNER_TYPE_ID": owner_type_id, "OWNER_ID": rid, "PROVIDER_ID": PROVIDER_ATENDIMENTO},
            "select": ["ID", "CREATED", "DIRECTION"],
            "order": {"CREATED": "ASC"},
        }

    return params


# ----------------------------------------------------------------- agregação
def agregar(
    reg: RegistroContas,
    registros: list[dict[str, Any]],
    comentarios: dict[int, list[dict[str, Any]]],
    atendimentos: dict[int, list[dict[str, Any]]],
    *,
    campos_extra: list[str],
    desde: date | None,
    ate: date | None,
    incluir_por_registro: bool,
    incluir_mensagens: bool,
    incluir_mensagens_unicas: bool = False,
) -> dict[str, Any]:
    mensagens: list[dict[str, Any]] = []
    for r in registros:
        rid = int(r["ID"])
        for c in comentarios.get(rid, []):
            dados = interpretar_comentario(c.get("COMMENT"))
            if not dados:
                continue
            quando = _datahora(c.get("CREATED"))
            dia = _dia_br(quando)
            if dia and ((desde and dia < desde.isoformat()) or (ate and dia > ate.isoformat())):
                continue
            texto_modelo, modelo_id = normalizar_modelo(dados["texto"])  # id refinado ao agrupar
            mensagens.append(
                {
                    "registro_id": rid,
                    "comentario_id": c.get("ID"),
                    "data": c.get("CREATED"),
                    "_dt": quando,
                    "dia": dia,
                    "direcao": dados["direcao"],
                    "usuario_id": dados["usuario_id"],
                    "usuario_nome": dados["usuario_nome"],
                    "status": dados["status"],
                    "modelo_id": modelo_id,
                    "_texto_modelo": texto_modelo,
                }
            )

    mensagens.sort(key=lambda m: (m["_dt"] or _DT_MIN, m["registro_id"]))
    enviadas = [m for m in mensagens if m["direcao"] == "enviada"]
    recebidas = [m for m in mensagens if m["direcao"] == "recebida"]

    # Modelos: mensagens com texto parecido (só variáveis diferentes) formam um grupo; o mesmo
    # grupo em 2+ registros = template provável.
    grupo_de, textos_grupo = agrupar_modelos([m["_texto_modelo"] for m in enviadas])
    ids_grupo = [normalizar_modelo(t)[1] for t in textos_grupo]
    for m, g in zip(enviadas, grupo_de):
        m["modelo_id"] = ids_grupo[g]
        m["_grupo"] = g
    por_modelo: dict[str, dict[str, Any]] = {}
    for m in enviadas:
        p = por_modelo.setdefault(
            m["modelo_id"],
            {
                "modelo_id": m["modelo_id"],
                "texto": reg.texto(textos_grupo[m["_grupo"]][:MAX_TEXTO_MODELO]),
                "enviadas": 0,
                "_registros": set(),
                "_usuarios": set(),
                "por_status": Counter(),
                "primeira_em": m["data"],
                "ultima_em": m["data"],
            },
        )
        p["enviadas"] += 1
        p["_registros"].add(m["registro_id"])
        if m["usuario_id"] is not None:
            p["_usuarios"].add(m["usuario_id"])
        p["por_status"][m["status"] or "(sem status)"] += 1
        if m["_dt"] and (_datahora(p["primeira_em"]) or m["_dt"]) > m["_dt"]:
            p["primeira_em"] = m["data"]
        if m["_dt"] and (_datahora(p["ultima_em"]) or m["_dt"]) < m["_dt"]:
            p["ultima_em"] = m["data"]
    modelos: list[dict[str, Any]] = []
    unicas: list[dict[str, Any]] = []
    for p in sorted(por_modelo.values(), key=lambda x: (-x["enviadas"], x["modelo_id"])):
        regs = p.pop("_registros")
        p["registros"] = len(regs)
        p["usuarios"] = sorted(p.pop("_usuarios"))
        p["tipo"] = "template_provavel" if len(regs) >= 2 else "mensagem_unica"
        p["por_status"] = dict(p["por_status"])
        (modelos if p["tipo"] == "template_provavel" else unicas).append(p)
    status_unicas: Counter = Counter()
    for p in unicas:
        status_unicas.update(p["por_status"])
    resumo_unicas = {
        "grupos": len(unicas),
        "enviadas": sum(p["enviadas"] for p in unicas),
        "por_status": dict(status_unicas),
        "descricao": "Mensagens cujo texto aparece em um único registro (mensagem livre ou template usado uma vez).",
    }
    if incluir_mensagens_unicas:
        modelos.extend(unicas)

    por_usuario: dict[Any, dict[str, Any]] = {}
    for m in enviadas:
        u = por_usuario.setdefault(
            m["usuario_id"], {"usuario_id": m["usuario_id"], "nome": m["usuario_nome"], "enviadas": 0, "_regs": set()}
        )
        u["enviadas"] += 1
        u["_regs"].add(m["registro_id"])
    usuarios = []
    for u in sorted(por_usuario.values(), key=lambda x: -x["enviadas"]):
        u["registros"] = len(u.pop("_regs"))
        usuarios.append(u)

    por_dia: dict[str, Counter] = defaultdict(Counter)
    for m in mensagens:
        por_dia[m["dia"] or "(sem data)"][m["direcao"] + "s"] += 1

    # Cruzamento por registro com os atendimentos de WhatsApp (Canal Aberto).
    campos_por_id = {int(r["ID"]): r for r in registros}
    msgs_por_registro: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for m in mensagens:
        msgs_por_registro[m["registro_id"]].append(m)
    por_registro = []
    responderam = 0
    for rid, msgs in sorted(msgs_por_registro.items()):
        env = [m for m in msgs if m["direcao"] == "enviada"]
        datas_env = sorted(m["_dt"] for m in env if m["_dt"])
        primeira = datas_env[0] if datas_env else None
        atend = atendimentos.get(rid, [])
        entrada_apos = [
            a
            for a in atend
            if str(a.get("DIRECTION")) == "1" and primeira and (_datahora(a.get("CREATED")) or primeira) >= primeira
        ]
        respondeu = bool(entrada_apos) or any(m["direcao"] == "recebida" for m in msgs)
        responderam += respondeu and bool(env)
        item: dict[str, Any] = {"id": rid}
        for campo in campos_extra:
            item[campo] = campos_por_id.get(rid, {}).get(campo)
        item.update(
            {
                "enviadas": len(env),
                "recebidas": len(msgs) - len(env),
                "modelos": sorted({m["modelo_id"] for m in env}),
                "por_status": dict(Counter(m["status"] or "(sem status)" for m in env)),
                "primeira_enviada_em": min((m["data"] for m in env if m["_dt"] == primeira), default=None),
                "ultima_enviada_em": max(env, key=lambda m: m["_dt"] or _DT_MIN)["data"]
                if env
                else None,
                "atendimentos_whatsapp": len(atend),
                "atendimentos_iniciados_pelo_cliente_apos_envio": len(entrada_apos),
                "respondeu_apos_envio": respondeu,
            }
        )
        por_registro.append(item)

    com_envio = sum(1 for msgs in msgs_por_registro.values() if any(m["direcao"] == "enviada" for m in msgs))
    resposta: dict[str, Any] = {
        "registros_analisados": len(registros),
        "registros_com_mensagem": len(msgs_por_registro),
        "registros_com_envio": com_envio,
        "mensagens": {"enviadas": len(enviadas), "recebidas": len(recebidas)},
        "por_status": dict(Counter(m["status"] or "(sem status)" for m in enviadas)),
        "por_modelo": modelos,
        "mensagens_unicas": resumo_unicas,
        "por_usuario": usuarios,
        "por_dia": [{"dia": d, "enviadas": c["enviadas"], "recebidas": c["recebidas"]} for d, c in sorted(por_dia.items())],
        "respostas": {
            "registros_que_responderam_apos_envio": responderam,
            "taxa_resposta": round(responderam / com_envio, 4) if com_envio else None,
            "criterio": "Registro com mensagem enviada que depois teve atendimento de WhatsApp iniciado pelo cliente "
            "(atividade IMOPENLINES_SESSION, DIRECTION=1) ou comentário de mensagem recebida.",
        },
    }
    if incluir_por_registro:
        resposta["por_registro"] = por_registro
    if incluir_mensagens:
        resposta["mensagens_detalhe"] = [
            {k: v for k, v in m.items() if not k.startswith("_")} | {"texto": reg.texto(m["_texto_modelo"])}
            for m in sorted(mensagens, key=lambda m: (m["registro_id"], str(m["data"])))
        ]
    return resposta


# ----------------------------------------------------------------- ferramenta
def registrar(mcp: MCPServer, reg: RegistroContas) -> None:
    @mcp.tool(
        description=PREFIXO_CONTA
        + "Analisa MENSAGENS DE WHATSAPP enviadas pelo CRM que ficam registradas como COMENTÁRIO na timeline "
        "(texto 'Mensagem enviada por WhatsApp', padrão de alguns apps de WhatsApp do Marketplace) — inclusive templates — para um conjunto de "
        "leads ou negócios. Seleciona os registros pelo filtro/período (como listar_leads/listar_negocios), lê os "
        "comentários de cada um em lote e devolve: total enviado/recebido, por modelo (templates agrupados por "
        "similaridade do texto; partes que variam, como nome do contato, empresa ou SDR, aparecem como {nome}/{var}; "
        "'template_provavel' = usado em 2+ registros; textos de um só registro vêm resumidos em mensagens_unicas), "
        "por usuário (SDR), "
        "por status de entrega (entregue/lida...), por dia (fuso de referência) e, com incluir_por_registro=true, por registro, cruzando com os "
        "atendimentos de WhatsApp do Canal Aberto para indicar se o lead respondeu após o envio. "
        "mensagens_de/mensagens_ate filtram as MENSAGENS pela data de envio; data_inicio/data_fim filtram os "
        "REGISTROS. Use 'campos' para trazer campos do registro (ex.: STATUS_ID, SOURCE_ID, UF_CRM_*) e cruzar. "
        "Custo: ~1 requisição por 50 registros (+1 por 50 registros com mensagem). Telefones não são expostos.",
        annotations=SOMENTE_LEITURA,
    )
    async def analisar_mensagens_whatsapp(
        entidade: Annotated[EntidadeMensagens, Field(description="Registros a analisar: lead ou negocio.")],
        conta: ParamConta = None,
        filtro: ParamFiltro = None,
        data_inicio: ParamDataInicio = None,
        data_fim: ParamDataFim = None,
        campo_data: Annotated[
            Literal["DATE_CREATE", "DATE_MODIFY"],
            Field(description="Campo de data do REGISTRO usado por data_inicio/data_fim."),
        ] = "DATE_CREATE",
        mensagens_de: Annotated[
            str | None, Field(description="Só mensagens enviadas a partir deste dia (AAAA-MM-DD, fuso de referência).")
        ] = None,
        mensagens_ate: Annotated[
            str | None, Field(description="Só mensagens enviadas até este dia, inclusive (AAAA-MM-DD).")
        ] = None,
        campos: ParamCampos = None,
        incluir_por_registro: Annotated[
            bool,
            Field(description="Incluir a lista por registro (só registros com mensagem): enviadas, modelos, status, "
                  "atendimentos e se respondeu. Use para cruzar com leads/negócios (ex.: mensagens por negócio)."),
        ] = False,
        incluir_mensagens_unicas: Annotated[
            bool, Field(description="Listar também, em por_modelo, os textos usados em um único registro.")
        ] = False,
        incluir_mensagens: Annotated[
            bool, Field(description="Incluir cada mensagem individual (texto sem a saudação personalizada).")
        ] = False,
        limite: ParamLimite = None,
    ) -> dict[str, Any]:
        async def acao(cli: BitrixClient, _c: Conta) -> dict[str, Any]:
            desde = _data_param(mensagens_de, "mensagens_de")
            ate = _data_param(mensagens_ate, "mensagens_ate")
            if desde and ate and ate < desde:
                raise ValueError("mensagens_ate é anterior a mensagens_de.")
            extras = [c for c in (reg.sanitizador.filtrar_select(campos) or []) if c.upper() != "ID"]
            f = aplicar_periodo(filtro, campo_data, data_inicio, data_fim)
            lista = await cli.listar(
                METODOS_REGISTROS[entidade], {"filter": f, "select": ["ID", *extras]}, limite=limite, campo_id="ID"
            )
            registros = [dict(r) for r in lista.registros if isinstance(r, Mapping) and r.get("ID") is not None]
            ids = [int(r["ID"]) for r in registros]

            comentarios = await _listar_por_registro(
                cli, METODO_COMENTARIOS, _params_comentarios(TIPO_TIMELINE[entidade]), ids, "c"
            )
            com_mensagem = [
                rid for rid in ids if any(interpretar_comentario(c.get("COMMENT")) for c in comentarios.get(rid, []))
            ]
            atendimentos = await _listar_por_registro(
                cli, METODO_ATIVIDADES, _params_atendimentos(OWNER_TYPE_ID[entidade]), com_mensagem, "a"
            )

            resposta = agregar(
                reg,
                registros,
                comentarios,
                atendimentos,
                campos_extra=extras,
                desde=desde,
                ate=ate,
                incluir_por_registro=incluir_por_registro,
                incluir_mensagens=incluir_mensagens,
                incluir_mensagens_unicas=incluir_mensagens_unicas,
            )
            resposta = {
                "entidade": entidade,
                "criterio": {
                    "filtro_registros": f,
                    "mensagens_de": desde.isoformat() if desde else None,
                    "mensagens_ate": ate.isoformat() if ate else None,
                },
                **resposta,
            }
            if lista.total is not None and lista.total > len(registros):
                resposta["aviso"] = (
                    f"Análise parcial: {len(registros)} de {lista.total} registros que atendem ao filtro "
                    f"(máx. {cli.max_registros} por chamada). Divida o período para cobrir todos."
                )
            return resposta

        return await executar(reg, conta, acao, ferramenta="analisar_mensagens_whatsapp")
