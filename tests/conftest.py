"""Fixtures: um Bitrix24 falso (httpx.MockTransport) que registra todas as chamadas."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from bitrix24_mcp.config import carregar_configuracao
from bitrix24_mcp.server import criar_servidor

TOKENS = {
    "conta1": "tokenSECRETO1aaaa",
    "conta2": "tokenSECRETO2bbbb",
    "conta3": "tokenSECRETO3cccc",
    "conta4": "tokenSECRETO4dddd",
}


def env_quatro_contas(**extra: str) -> dict[str, str]:
    env = {"BITRIX_CONTAS": "conta1,conta2,conta3,conta4", "MAX_REGISTROS": "500"}
    for i, (alias, token) in enumerate(TOKENS.items(), start=1):
        env[f"BITRIX_{alias.upper()}_WEBHOOK"] = f"https://portal{i}.bitrix24.com.br/rest/{i}/{token}/"
        env[f"BITRIX_{alias.upper()}_NOME"] = f"Portal {i}"
        env[f"BITRIX_{alias.upper()}_DESCRICAO"] = f"Descrição {i}"
    env.update(extra)
    return env


def _aninhar(pares: list[tuple[str, str]]) -> dict[str, Any]:
    """Converte 'filter[>ID]=1&select[0]=ID' de volta em estrutura aninhada."""
    raiz: dict[str, Any] = {}
    for chave, valor in pares:
        partes = re.findall(r"[^\[\]]+", chave)
        no = raiz
        for p in partes[:-1]:
            no = no.setdefault(p, {})
        no[partes[-1]] = valor
    return raiz


class FakeBitrix:
    """Simula portais Bitrix24. ``chamadas`` contém (host, metodo, params) de cada
    requisição HTTP real; ``metodos_executados`` inclui também os comandos internos de batch."""

    def __init__(self, total: int = 3):
        self.total = total
        self.chamadas: list[tuple[str, str, dict[str, Any]]] = []
        self.metodos_executados: list[str] = []
        self.handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {}
        self.total_sessoes = 3
        self.mensagens_conversa = 3

    def historico(self, params: dict[str, Any]) -> dict[str, Any]:
        """Histórico paginado por LAST_ID (mensagens mais antigas a cada página)."""
        ids = list(range(1, self.mensagens_conversa + 1))
        if params.get("LAST_ID"):
            ids = [i for i in ids if i < int(params["LAST_ID"])]
        limite = int(params.get("LIMIT", 50))
        pagina = ids[-limite:]
        mensagens = {
            str(i): {"id": i, "chatid": 101, "senderid": (0 if i == 1 else (900 if i % 2 else 7)),
                     "date": f"2026-11-10T10:{i:02d}:00+03:00",
                     "text": f"msg {i} fone 11 90000-0000" if i % 2 else f"resposta {i}[br]linha",
                     "params": {"FILE_ID": [55]} if i == 2 else {}}
            for i in reversed(pagina)
        }
        return {
            "chatId": 101, "sessionId": int(params.get("SESSION_ID") or 33),
            "message": mensagens,
            "users": {"900": {"id": 900, "name": "Cliente Fulano", "connector": True, "bot": False},
                      "7": {"id": 7, "name": "Operador Beltrano", "connector": False, "bot": False}},
            "files": {"55": {"id": 55, "name": "proposta.pdf", "type": "file"}},
            "nextId": pagina[0] if pagina else 0, "nextDate": 0,
            "hasNextPage": bool(pagina) and pagina[0] > 1,
        }

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    # ---------------------------------------------------------------- respostas
    def _pagina(self, params: dict[str, Any], gerar: Callable[[int], dict[str, Any]]) -> dict[str, Any]:
        start = int(params.get("start", 0) or 0)
        ids = list(range(1, self.total + 1))
        filtro = params.get("filter") or {}
        maior = filtro.get(">ID") or filtro.get(">id")
        if maior is not None:
            ids = [i for i in ids if i > int(maior)]
            start = 0 if start == -1 else start
        pagina = ids[start : start + 50]
        corpo: dict[str, Any] = {"result": [gerar(i) for i in pagina]}
        if int(params.get("start", 0) or 0) != -1:
            corpo["total"] = len(ids)
            if start + 50 < len(ids):
                corpo["next"] = start + 50
        return corpo

    def responder(self, metodo: str, params: dict[str, Any]) -> dict[str, Any]:
        self.metodos_executados.append(metodo)
        if metodo in self.handlers:
            return self.handlers[metodo](params)
        if metodo in {"crm.lead.list", "crm.deal.list", "crm.contact.list", "crm.company.list", "crm.activity.list"}:
            return self._pagina(
                params,
                lambda i: {
                    "ID": str(i),
                    "TITLE": f"Registro {i}",
                    "PHONE": [{"VALUE": "+5511900000000", "VALUE_TYPE": "WORK"}],
                    "EMAIL": [{"VALUE": "fulano@example.com"}],
                    "UF_CRM_CPF": "000.000.000-00",
                },
            )
        if metodo.endswith(".get") and metodo.startswith("crm.") and metodo != "crm.item.get":
            return {"result": {"ID": str(params.get("id")), "TITLE": "X", "PHONE": [{"VALUE": "1"}]}}
        if metodo.endswith(".fields") and metodo != "crm.item.fields":
            return {
                "result": {
                    "ID": {"type": "integer", "isReadOnly": True, "title": "ID"},
                    "PHONE": {"type": "crm_multifield", "isMultiple": True, "title": "Telefone"},
                    "SOURCE_ID": {"type": "crm_status", "statusType": "SOURCE", "title": "Origem"},
                    "UF_CRM_1700": {
                        "type": "enumeration",
                        "title": "UF_CRM_1700",
                        "listLabel": "Segmento",
                        "formLabel": "Segmento",
                        "items": [{"ID": "1", "VALUE": "Varejo"}],
                    },
                }
            }
        if metodo == "crm.item.fields":
            return {"result": {"fields": {"id": {"type": "integer", "title": "ID", "upperName": "ID"}}}}
        if metodo == "crm.item.list":
            corpo = self._pagina(params, lambda i: {"id": i, "title": f"Item {i}", "ufCrm5Cpf": "1"})
            corpo["result"] = {"items": corpo["result"]}
            return corpo
        if metodo == "crm.type.list":
            return {"result": {"types": [{"id": 1, "entityTypeId": 1036, "title": "Projetos"}]}, "total": 1}
        if metodo == "crm.category.list":
            return {"result": {"categories": [{"id": 0, "name": "Geral", "isDefault": "Y"}, {"id": 3, "name": "Parceiros"}]}, "total": 2}
        if metodo == "crm.status.list":
            eid = (params.get("filter") or {}).get("ENTITY_ID", "")
            prefixo = "" if eid in ("DEAL_STAGE", "STATUS", "SOURCE") else "C3:"
            return {
                "result": [
                    {"STATUS_ID": f"{prefixo}NEW", "NAME": "Novo", "SORT": "10", "SEMANTICS": None, "ENTITY_ID": eid},
                    {"STATUS_ID": f"{prefixo}WON", "NAME": "Ganho", "SORT": "20", "SEMANTICS": "S", "ENTITY_ID": eid},
                ],
                "total": 2,
            }
        if metodo == "user.get":
            return self._pagina(
                params,
                lambda i: {"ID": str(i), "NAME": "Fulano", "LAST_NAME": "de Tal", "EMAIL": "fulano@example.com",
                           "PERSONAL_MOBILE": "999", "UF_DEPARTMENT": [1]},
            )
        if metodo == "imopenlines.config.list.get":
            return {"result": [{"ID": "1", "LINE_NAME": "WhatsApp Vendas", "ACTIVE": "Y", "CRM": "Y"}]}
        if metodo == "imopenlines.v2.Session.list":
            offset, limite = int(params.get("offset", 0)), int(params.get("limit", 50))
            ids = list(range(1, self.total_sessoes + 1))
            pagina = ids[offset : offset + limite]
            return {"result": {"sessions": [
                {"id": i, "chatId": 100 + i, "configId": 1, "source": "wz_whatsapp", "operatorId": 7, "userId": 900,
                 "userCode": "wz|1|5511900000000|9", "status": "closed", "dateCreate": "2026-11-10T10:00:00+03:00",
                 "crmEntityType": "LEAD", "crmEntityId": 55, "messageCount": 4}
                for i in pagina], "hasNextPage": offset + limite < len(ids)}}
        if metodo == "imopenlines.session.history.get":
            return {"result": self.historico(params)}
        if metodo == "imopenlines.crm.chat.get":
            return {"result": [{"CHAT_ID": "101", "CONNECTOR_ID": "wz_whatsapp", "CONNECTOR_TITLE": "WhatsApp"}]}
        if metodo == "voximplant.statistic.get":
            return self._pagina(params, lambda i: {
                "ID": str(i), "CALL_TYPE": "2", "CALL_FAILED_CODE": "304" if i % 2 else "200", "CALL_DURATION": "35",
                "CALL_START_DATE": "2026-11-20T09:00:00+03:00", "PHONE_NUMBER": "+5511900000000", "PORTAL_USER_ID": "7",
                "CRM_ENTITY_TYPE": "LEAD", "CRM_ENTITY_ID": "55", "CRM_ACTIVITY_ID": "300", "CALL_RECORD_URL": "https://x/rec.mp3",
                "TRANSCRIPT_ID": "9", "TRANSCRIPT_PENDING": "N"})
        if metodo == "crm.activity.call.getTranscript":
            return {"result": {"transcription": "Cliente: meu cpf é 000.000.000-00 e o email fulano@example.com"}}
        if metodo == "crm.stagehistory.list":
            return {"result": {"items": [{"ID": "1", "TYPE_ID": "1", "OWNER_ID": "10",
                                          "CREATED_TIME": "2026-11-03T10:00:00+03:00",
                                          "STATUS_ID": "NEW", "STATUS_SEMANTIC_ID": "P"}]}}
        if metodo == "crm.timeline.comment.list":
            return self._pagina(params, lambda i: {"ID": str(i), "CREATED": "2026-11-01T10:00:00+03:00", "AUTHOR_ID": "7",
                                                   "COMMENT": "Ligar no (11) 90000-0000[br]ok"})
        return {"error": "ERROR_METHOD_NOT_FOUND", "error_description": "Method not found!"}

    def _handle(self, request: httpx.Request) -> httpx.Response:
        url = urlsplit(str(request.url))
        metodo = url.path.rsplit("/", 1)[-1].removesuffix(".json")
        params = json.loads(request.content or b"{}")
        self.chamadas.append((url.hostname or "", metodo, params))
        if metodo == "batch":
            resultados, totais, proximos = {}, {}, {}
            for chave, comando in (params.get("cmd") or {}).items():
                sub, _, qs = comando.partition("?")
                corpo = self.responder(sub, _aninhar(parse_qsl(qs, keep_blank_values=True)))
                resultados[chave] = corpo.get("result")
                if "total" in corpo:
                    totais[chave] = corpo["total"]
                if "next" in corpo:
                    proximos[chave] = corpo["next"]
            return httpx.Response(
                200,
                json={"result": {"result": resultados, "result_error": [], "result_total": totais, "result_next": proximos}},
            )
        corpo = self.responder(metodo, params)
        status = 400 if "error" in corpo else 200
        return httpx.Response(status, json=corpo)


@pytest.fixture
def fake() -> FakeBitrix:
    return FakeBitrix()


@pytest.fixture
def servidor(fake: FakeBitrix):
    config = carregar_configuracao(env_quatro_contas())
    mcp, reg = criar_servidor(config, transport=fake.transport, intervalo_min=0.0, backoff_base=0.0)
    return mcp, reg


def conteudo(resultado: Any) -> dict[str, Any]:
    """Extrai o dict estruturado de um CallToolResult."""
    return resultado.structured_content
