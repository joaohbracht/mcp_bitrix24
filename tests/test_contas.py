"""Multi-contas: carregamento, isolamento, seleção obrigatória e conta='todas'."""

from __future__ import annotations

import json
import logging

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bitrix24_mcp.config import carregar_configuracao
from bitrix24_mcp.registry import RegistroContas
from bitrix24_mcp.server import criar_servidor
from tests.conftest import TOKENS, conteudo, env_quatro_contas
from bitrix24_mcp.tools._base import FERRAMENTAS_ACEITAM_TODAS
from tests.test_ferramentas import ARGUMENTOS, FERRAMENTAS_ESPERADAS

FERRAMENTAS_COM_CONTA = sorted(FERRAMENTAS_ESPERADAS - {"listar_contas"})


# ----------------------------------------------------------------- carregamento
def test_quatro_contas_geram_quatro_clientes_isolados():
    reg = RegistroContas(carregar_configuracao(env_quatro_contas()))
    assert reg.aliases == ["conta1", "conta2", "conta3", "conta4"]
    clientes = [reg.cliente(a) for a in reg.aliases]
    assert len({id(c) for c in clientes}) == 4
    assert len({id(c._lock) for c in clientes}) == 4  # rate limit independente
    assert len({id(c._http) for c in clientes}) == 4
    assert [c.conta.webhook for c in clientes] == [
        f"https://portal{i}.bitrix24.com.br/rest/{i}/{t}/" for i, t in enumerate(TOKENS.values(), start=1)
    ]


@pytest.mark.parametrize(
    "estrago",
    [
        {"BITRIX_CONTA2_WEBHOOK": ""},
        {"BITRIX_CONTA2_WEBHOOK": "http://portal2.bitrix24.com.br/rest/2/abc/"},
        {"BITRIX_CONTA2_WEBHOOK": "https://portal2.bitrix24.com.br/rest/abc/"},
        {"BITRIX_CONTA2_WEBHOOK": "https://portal2.bitrix24.com.br/api/2/tokenSECRETO2bbbb/"},
    ],
)
def test_conta_invalida_nao_impede_as_outras(caplog, estrago):
    caplog.set_level(logging.ERROR)
    config = carregar_configuracao(env_quatro_contas(**estrago))
    assert [c.alias for c in config.contas] == ["conta1", "conta3", "conta4"]
    assert any("conta2" in r.getMessage() for r in caplog.records)
    assert "tokenSECRETO2bbbb" not in caplog.text


def test_alias_duplicado_invalido_e_reservado(caplog):
    env = env_quatro_contas(BITRIX_CONTAS="conta1,conta1,Conta 2,todas,conta3")
    config = carregar_configuracao(env)
    assert [c.alias for c in config.contas] == ["conta1", "conta3"]


def test_webhook_sem_barra_final_e_normalizado():
    env = env_quatro_contas(BITRIX_CONTA1_WEBHOOK="https://portal1.bitrix24.com.br/rest/1/abc")
    config = carregar_configuracao(env)
    assert config.contas[0].webhook.endswith("/rest/1/abc/")


def test_repr_da_conta_nao_mostra_webhook():
    config = carregar_configuracao(env_quatro_contas())
    assert "tokenSECRETO" not in repr(config)


# ----------------------------------------------------------------- listar_contas
async def test_listar_contas_nunca_expoe_webhook(servidor):
    mcp, _ = servidor
    resultado = await mcp.call_tool("listar_contas", {})
    texto = json.dumps(conteudo(resultado)) + "".join(c.text for c in resultado.content)
    for token in TOKENS.values():
        assert token not in texto
    assert "/rest/" not in texto and "webhook" not in texto.lower()
    assert conteudo(resultado)["contas"][0] == {"alias": "conta1", "nome": "Portal 1", "descricao": "Descrição 1"}


# ----------------------------------------------------------------- conta obrigatória
@pytest.mark.parametrize("nome", FERRAMENTAS_COM_CONTA)
@pytest.mark.parametrize("conta", [None, "", "   ", "inexistente", "CONTA9"])
async def test_conta_ausente_ou_invalida_nao_faz_requisicao(servidor, fake, nome, conta):
    mcp, _ = servidor
    args = dict(ARGUMENTOS.get(nome, {}))
    if conta is not None:
        args["conta"] = conta
    with pytest.raises(ToolError) as exc:
        await mcp.call_tool(nome, args)
    msg = str(exc.value)
    assert "'conta1' (Portal 1)" in msg and "'conta4' (Portal 4)" in msg
    assert "Confirme com o usuário" in msg
    assert fake.chamadas == []


@pytest.mark.parametrize("nome", sorted(set(FERRAMENTAS_COM_CONTA) - FERRAMENTAS_ACEITAM_TODAS))
async def test_todas_rejeitada_nas_demais_ferramentas(servidor, fake, nome):
    mcp, _ = servidor
    args = {**ARGUMENTOS.get(nome, {}), "conta": "todas"}
    with pytest.raises(ToolError, match="só é aceita"):
        await mcp.call_tool(nome, args)
    assert fake.chamadas == []


def test_schema_conta_obrigatorio_com_enum(servidor):
    mcp, _ = servidor
    for tool in mcp._tool_manager.list_tools():
        if tool.name == "listar_contas":
            assert "conta" not in tool.parameters.get("properties", {})
            continue
        assert "conta" in tool.parameters["required"], tool.name
        esquema = tool.parameters["properties"]["conta"]
        assert "default" not in esquema
        esperado = ["conta1", "conta2", "conta3", "conta4"]
        if tool.name in FERRAMENTAS_ACEITAM_TODAS:
            esperado.append("todas")
        assert esquema["enum"] == esperado, tool.name


async def test_contar_todas_agrupado_por_conta(servidor, fake):
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("contar", {"conta": "todas", "entidade": "negocio",
                                                    "filtro": {"STAGE_SEMANTIC_ID": "S"}}))
    assert [r["conta"]["alias"] for r in dados["resultados"]] == ["conta1", "conta2", "conta3", "conta4"]
    assert all(r["total"] == 3 for r in dados["resultados"])
    assert dados["total_geral"] == 12
    hosts = sorted(h for h, _, _ in fake.chamadas)
    assert hosts == [f"portal{i}.bitrix24.com.br" for i in range(1, 5)]


async def test_listar_funis_todas(servidor):
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("listar_funis_e_etapas", {"conta": "todas"}))
    assert len(dados["resultados"]) == 4
    assert "não são comparáveis" in dados["aviso_ids"].lower() or "NÃO são comparáveis" in dados["aviso_ids"]


async def test_todas_com_falha_em_uma_conta_retorna_as_demais(fake):
    def falha_portal2(params):
        return {"total": 7, "result": []}

    config = carregar_configuracao(env_quatro_contas())
    mcp, reg = criar_servidor(config, transport=fake.transport, intervalo_min=0, backoff_base=0)
    original = fake._handle

    def handle(request):
        if request.url.host == "portal2.bitrix24.com.br":
            import httpx
            fake.chamadas.append((request.url.host, "x", {}))
            return httpx.Response(401, json={"error": "INVALID_CREDENTIALS", "error_description": "bad"})
        return original(request)

    import httpx
    for alias in reg.aliases:
        reg.cliente(alias)._http._transport = httpx.MockTransport(handle)
    dados = conteudo(await mcp.call_tool("contar", {"conta": "todas", "entidade": "lead"}))
    por_conta = {r["conta"]["alias"]: r for r in dados["resultados"]}
    assert "Acesso negado" in por_conta["conta2"]["erro"]
    assert por_conta["conta1"]["total"] == 3
    assert dados["total_geral"] == 9


async def test_resposta_identifica_conta_no_topo(servidor):
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("listar_leads", {"conta": "conta3"}))
    assert list(dados)[0] == "conta"
    assert dados["conta"] == {"alias": "conta3", "nome": "Portal 3"}


def test_instrucoes_reforcam_confirmacao(servidor):
    mcp, _ = servidor
    instr = mcp.instructions
    assert "4 portais" in instr and "NÃO são comparáveis" in instr and "SEMPRE confirme" in instr
    assert "tokenSECRETO" not in instr


def test_placeholders_nao_substituidos_contam_como_vazios():
    from bitrix24_mcp.config import carregar_contas

    contas = carregar_contas({
        "BITRIX_CONTAS": "conta1,conta2",
        "BITRIX_CONTA1_WEBHOOK": "https://exemplo.bitrix24.com.br/rest/1/abc123/",
        "BITRIX_CONTA1_NOME": "${user_config.nome_conta1}",
        "BITRIX_CONTA1_DESCRICAO": "${user_config.descricao_conta1}",
        "BITRIX_CONTA2_WEBHOOK": "${user_config.webhook_conta2}",
    })
    assert [(c.alias, c.nome, c.descricao) for c in contas] == [("conta1", "conta1", "")]


# ----------------------------------------------------------------- um único portal (extensão .mcpb)
@pytest.fixture
def servidor_unico(fake):
    env = {
        "BITRIX_CONTAS": "conta1",
        "BITRIX_CONTA1_WEBHOOK": f"https://portal1.bitrix24.com.br/rest/1/{TOKENS['conta1']}/",
        "BITRIX_CONTA1_NOME": "Bitrix24",
    }
    mcp, _ = criar_servidor(carregar_configuracao(env), transport=fake.transport, intervalo_min=0, backoff_base=0)
    return mcp


@pytest.mark.parametrize("nome", FERRAMENTAS_COM_CONTA)
async def test_conta_unica_dispensa_parametro_conta(servidor_unico, fake, nome):
    resultado = await servidor_unico.call_tool(nome, dict(ARGUMENTOS.get(nome, {})))
    assert not resultado.is_error, resultado
    assert conteudo(resultado)["conta"] == {"alias": "conta1", "nome": "Bitrix24"}
    assert {h for h, _, _ in fake.chamadas} == {"portal1.bitrix24.com.br"}


async def test_conta_unica_ainda_recusa_alias_inexistente(servidor_unico, fake):
    with pytest.raises(ToolError, match="não existe"):
        await servidor_unico.call_tool("listar_leads", {"conta": "conta2"})
    assert fake.chamadas == []


def test_conta_unica_schema_opcional_e_sem_pergunta(servidor_unico):
    for tool in servidor_unico._tool_manager.list_tools():
        if tool.name == "listar_contas":
            continue
        assert "conta" not in tool.parameters["required"], tool.name
        assert tool.parameters["properties"]["conta"]["enum"] == ["conta1"], tool.name
        assert "PERGUNTE" not in tool.description, tool.name
    instr = servidor_unico.instructions
    assert "único portal" in instr and "SEMPRE confirme" not in instr and "todas" not in instr
    assert "tokenSECRETO" not in instr
