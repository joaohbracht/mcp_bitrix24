"""Conversas de Canais Abertos, chamadas, transcrições e comentários."""

from __future__ import annotations

import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bitrix24_mcp.allowlist import METODOS_PERMITIDOS
from bitrix24_mcp.config import carregar_configuracao
from bitrix24_mcp.server import criar_servidor
from tests.conftest import conteudo, env_quatro_contas


def test_tarefas_removidas(servidor):
    mcp, _ = servidor
    assert "listar_tarefas" not in {t.name for t in mcp._tool_manager.list_tools()}
    assert not any(m.startswith("tasks.") for m in METODOS_PERMITIDOS)
    contar = mcp._tool_manager.get_tool("contar")
    assert "tarefa" not in json.dumps(contar.parameters)


async def test_obter_conversa_ordem_lados_anexos_e_mascara(servidor, fake):
    mcp, _ = servidor
    fake.mensagens_conversa = 5
    dados = conteudo(await mcp.call_tool("obter_conversa", {"conta": "conta1", "sessao_id": 33}))
    msgs = dados["mensagens"]
    assert [m["id"] for m in msgs] == [2, 3, 4, 5]  # cronológica, sem a mensagem de sistema (id 1)
    assert [m["lado"] for m in msgs] == ["operador", "cliente", "operador", "cliente"]
    assert msgs[1]["autor"] == "Cliente Fulano"
    assert msgs[0]["arquivos"] == [{"nome": "proposta.pdf", "tipo": "file"}]
    assert msgs[0]["texto"] == "resposta 2\nlinha"
    assert "90000" not in json.dumps(dados) and "[TELEFONE]" in msgs[1]["texto"]
    assert fake.chamadas[0][2]["SESSION_ID"] == 33


async def test_obter_conversa_inclui_sistema_quando_pedido(servidor):
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("obter_conversa", {"conta": "conta1", "chat_id": 101,
                                                            "incluir_mensagens_sistema": True}))
    assert dados["mensagens"][0]["lado"] == "sistema"


async def test_obter_conversa_pagina_por_last_id_e_trunca(servidor, fake):
    mcp, _ = servidor
    fake.mensagens_conversa = 450
    dados = conteudo(await mcp.call_tool("obter_conversa", {"conta": "conta1", "sessao_id": 33, "limite": 300}))
    chamadas = [p for _, m, p in fake.chamadas if m == "imopenlines.session.history.get"]
    assert [p["LIMIT"] for p in chamadas] == [200, 100]
    assert chamadas[1]["LAST_ID"] == 251
    assert "truncada" in dados["aviso"]


async def test_obter_conversa_exige_sessao_ou_chat(servidor, fake):
    mcp, _ = servidor
    with pytest.raises(ToolError, match="sessao_id ou chat_id"):
        await mcp.call_tool("obter_conversa", {"conta": "conta1"})
    assert fake.chamadas == []


async def test_mascara_pode_ser_desligada(fake):
    config = carregar_configuracao(env_quatro_contas(MASCARAR_DADOS_EM_TEXTO="false"))
    mcp, _ = criar_servidor(config, transport=fake.transport, intervalo_min=0)
    dados = conteudo(await mcp.call_tool("obter_transcricao_chamada", {"conta": "conta1", "atividade_id": 300}))
    assert "000.000.000-00" in dados["transcricao"]


async def test_listar_atendimentos_pagina_e_nao_expoe_user_code(servidor, fake):
    mcp, _ = servidor
    fake.total_sessoes = 450
    dados = conteudo(await mcp.call_tool("listar_atendimentos", {
        "conta": "conta2", "data_inicio": "2026-11-01", "data_fim": "2026-11-30", "origem": "wz_whatsapp",
        "status": "closed", "limite": 450}))
    assert dados["retornados"] == 450 and "aviso" not in dados
    chamadas = [p for _, m, p in fake.chamadas if m == "imopenlines.v2.Session.list"]
    assert [(p["offset"], p["limit"]) for p in chamadas] == [(0, 200), (200, 200), (400, 50)]
    assert chamadas[0]["dateCreateFrom"] == "2026-11-01T00:00:00-03:00"
    assert chamadas[0]["dateCreateTo"] == "2026-11-30T23:59:59-03:00"
    assert chamadas[0]["source"] == "wz_whatsapp" and chamadas[0]["status"] == "closed"
    assert "5511900000000" not in json.dumps(dados)  # userCode traz o telefone do WhatsApp
    assert dados["registros"][0]["sessao_id"] == 1 and dados["registros"][0]["crm_id"] == 55


async def test_listar_atendimentos_avisa_quando_ha_mais(servidor, fake):
    mcp, _ = servidor
    fake.total_sessoes = 50
    dados = conteudo(await mcp.call_tool("listar_atendimentos", {
        "conta": "conta1", "data_inicio": "2026-11-01", "data_fim": "2026-11-30", "limite": 10}))
    assert dados["retornados"] == 10 and "Há mais atendimentos" in dados["aviso"]


@pytest.mark.parametrize("inicio,fim,erro", [
    ("2025-01-01", "2026-11-30", "366 dias"),
    ("2026-11-30", "2026-11-01", "anterior"),
    ("30/11/2026", "2026-12-01", "inválida"),
])
async def test_periodo_de_atendimentos_validado_sem_requisicao(servidor, fake, inicio, fim, erro):
    mcp, _ = servidor
    with pytest.raises(ToolError, match=erro):
        await mcp.call_tool("listar_atendimentos", {"conta": "conta1", "data_inicio": inicio, "data_fim": fim})
    assert fake.chamadas == []


async def test_listar_conversas_do_registro(servidor, fake):
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("listar_conversas_do_registro", {"conta": "conta1", "entidade": "negocio", "id": 9}))
    assert dados["conversas"] == [{"chat_id": "101", "conector": "wz_whatsapp", "canal": "WhatsApp"}]
    assert fake.chamadas[0][2] == {"CRM_ENTITY_TYPE": "deal", "CRM_ENTITY": 9, "ACTIVE_ONLY": "N"}


async def test_listar_chamadas_mapeia_e_oculta_telefone(servidor, fake):
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("listar_chamadas", {
        "conta": "conta1", "data_inicio": "2026-11-01", "data_fim": "2026-11-30", "tipo": "entrada", "operador_id": 7}))
    c = dados["registros"][0]
    assert c["tipo"] == "entrada" and c["resultado"] == "perdida" and c["tem_gravacao"] is True
    assert c["transcricao_disponivel"] is True and c["atividade_crm_id"] == "300"
    assert "telefone" not in c and "5511900000000" not in json.dumps(dados)  # PHONE em CAMPOS_OCULTOS
    assert "rec.mp3" not in json.dumps(dados)  # URL de gravação não é exposta
    params = fake.chamadas[0][2]
    assert params["FILTER"] == {">=CALL_START_DATE": "2026-11-01T00:00:00-03:00", "<CALL_START_DATE": "2026-12-01T00:00:00-03:00",
                                "CALL_TYPE": 2, "PORTAL_USER_ID": 7}
    assert params["SORT"] == "CALL_START_DATE" and params["ORDER"] == "DESC"


async def test_listar_chamadas_mostra_telefone_se_nao_oculto(fake):
    config = carregar_configuracao(env_quatro_contas(CAMPOS_OCULTOS="EMAIL"))
    mcp, _ = criar_servidor(config, transport=fake.transport, intervalo_min=0)
    dados = conteudo(await mcp.call_tool("listar_chamadas", {"conta": "conta1"}))
    assert dados["registros"][0]["telefone"] == "+5511900000000"


async def test_transcricao_mascarada(servidor, fake):
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("obter_transcricao_chamada", {"conta": "conta1", "atividade_id": 300}))
    assert dados["transcricao"] == "Cliente: meu cpf é [CPF] e o email [EMAIL]"
    assert fake.chamadas[0][1] == "crm.activity.call.getTranscript"
    assert fake.chamadas[0][2] == {"activityId": 300}


async def test_comentarios_timeline(servidor, fake):
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("listar_comentarios_timeline", {"conta": "conta1", "entidade": "contato", "id": 4}))
    assert dados["registros"][0]["comentario"] == "Ligar no [TELEFONE]\nok"
    assert fake.chamadas[0][2]["filter"] == {"ENTITY_ID": 4, "ENTITY_TYPE": "contact"}


async def test_contar_chamadas(servidor, fake):
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("contar", {"conta": "todas", "entidade": "chamada",
                                                    "data_inicio": "2026-11-01", "data_fim": "2026-11-30"}))
    assert dados["total_geral"] == 12
    assert fake.chamadas[0][2]["FILTER"] == {">=CALL_START_DATE": "2026-11-01T00:00:00-03:00", "<CALL_START_DATE": "2026-12-01T00:00:00-03:00"}


@pytest.mark.parametrize("metodo", [
    "imopenlines.session.start", "imopenlines.message.session.start", "imopenlines.crm.chat.user.add",
    "imopenlines.crm.message.add", "imopenlines.session.close", "imopenlines.operator.transfer",
    "voximplant.callback.start", "telephony.externalcall.register", "imopenlines.config.update",
    "im.message.add", "imconnector.send.messages", "messageservice.message.status.update",
])
def test_metodos_de_escrita_de_conversa_bloqueados(metodo):
    from bitrix24_mcp.allowlist import MetodoNaoPermitidoError, validar_metodo

    with pytest.raises(MetodoNaoPermitidoError):
        validar_metodo(metodo)
