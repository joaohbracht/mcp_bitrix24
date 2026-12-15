"""CAMPOS_OCULTOS em todas as respostas e mascaramento de segredos em logs."""

from __future__ import annotations

import pytest

import io
import json
import logging

from bitrix24_mcp.config import carregar_configuracao
from bitrix24_mcp.logging_setup import FORMATO, FiltroContaEMascara
from bitrix24_mcp.sanitize import Sanitizador, mascarar_segredos
from bitrix24_mcp.server import criar_servidor
from tests.conftest import conteudo, env_quatro_contas


def test_remove_recursivamente_inclusive_multivalor_e_camelcase():
    s = Sanitizador(["PHONE", "EMAIL", "UF_CRM_CPF", "UF_CRM_5_CPF"])
    dados = {
        "ID": 1,
        "PHONE": [{"VALUE": "1"}],
        "email": "a@b",
        "UF_CRM_CPF": "x",
        "ufCrm5Cpf": "y",
        "CONTATOS": [{"ID": 2, "EMAIL": [{"VALUE": "c@d"}], "NOME": "Z"}],
        "aninhado": {"lista": [[{"Phone": "9"}]]},
    }
    assert s.limpar(dados) == {"ID": 1, "CONTATOS": [{"ID": 2, "NOME": "Z"}], "aninhado": {"lista": [[{}]]}}


def test_filtrar_select():
    s = Sanitizador(["PHONE"])
    assert s.filtrar_select(["ID", "PHONE", "phone"]) == ["ID"]


async def test_campos_ocultos_aplicados_nas_ferramentas(fake):
    config = carregar_configuracao(env_quatro_contas(CAMPOS_OCULTOS="PHONE,EMAIL,UF_CRM_CPF,UF_CRM5_CPF"))
    mcp, _ = criar_servidor(config, transport=fake.transport, intervalo_min=0)
    dados = conteudo(await mcp.call_tool("listar_leads", {"conta": "conta1", "campos": ["ID", "PHONE", "TITLE"]}))
    texto = json.dumps(dados)
    assert "PHONE" not in texto and "EMAIL" not in texto and "000.000.000-00" not in texto
    assert fake.chamadas[0][2]["select"] == ["ID", "TITLE"]  # nem chega a pedir o campo oculto
    dados = conteudo(await mcp.call_tool("obter_contato", {"conta": "conta1", "id": 5}))
    assert "PHONE" not in json.dumps(dados)
    dados = conteudo(await mcp.call_tool("listar_itens_smart_process", {"conta": "conta1", "entity_type_id": 1036}))
    assert "ufCrm5Cpf" not in json.dumps(dados)


async def test_email_corporativo_pode_ser_ocultado(fake):
    config = carregar_configuracao(env_quatro_contas(CAMPOS_OCULTOS="PHONE,EMAIL,EMAIL_CORPORATIVO"))
    mcp, _ = criar_servidor(config, transport=fake.transport, intervalo_min=0)
    dados = conteudo(await mcp.call_tool("listar_usuarios", {"conta": "conta1"}))
    assert "email_corporativo" not in dados["registros"][0]


def test_mascarar_segredos():
    texto = "erro em https://empresa.bitrix24.com.br/rest/12/abcDEF123/crm.lead.list.json agora"
    saida = mascarar_segredos(texto)
    assert "abcDEF123" not in saida and "/rest/12/" not in saida
    assert mascarar_segredos("caminho /rest/7/tok999/ x") == "caminho /rest/***/***/ x"


def test_filtro_de_log_mascara_e_inclui_conta():
    buffer = io.StringIO()
    handler = logging.StreamHandler(buffer)
    handler.setFormatter(logging.Formatter(FORMATO))
    handler.addFilter(FiltroContaEMascara())
    log = logging.getLogger("teste.mascara")
    log.addHandler(handler)
    log.propagate = False
    log.error("url=%s", "https://x.bitrix24.com/rest/1/SEGREDO/")
    logging.LoggerAdapter(log, {"conta": "conta2"}).warning("ok")
    saida = buffer.getvalue()
    assert "SEGREDO" not in saida
    assert "[conta=-]" in saida and "[conta=conta2]" in saida


@pytest.mark.parametrize("texto", [
    "Feita para +1 415 555 0100",
    "De: 351210000000",
    "Para: +442079460000",
    "Recebida de 551100000000",
    "Ligar para (21) 1234-5678 ramal",
    "tel +1 (415) 555-0100",
])
def test_mascara_telefones_internacionais(texto):
    from bitrix24_mcp.sanitize import mascarar_dados_em_texto

    saida = mascarar_dados_em_texto(texto)
    assert "[TELEFONE]" in saida
    assert sum(c.isdigit() for c in saida) < 6


@pytest.mark.parametrize("texto", [
    "Criado em 2026-11-27 10:00:00",
    "2026-11-27T10:00:00+03:00",
    "Campo UF_CRM_1700000000000 preenchido",
    "Pedido 123456 com 6000 unidades, R$ 31.500,00",
    "CNPJ 00.000.000/0001-00",
])
def test_mascara_intl_preserva_datas_ids_e_valores(texto):
    from bitrix24_mcp.sanitize import mascarar_dados_em_texto

    assert "[TELEFONE]" not in mascarar_dados_em_texto(texto)
