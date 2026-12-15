"""Nenhuma ferramenta registrada usa método fora da allowlist; não existe ferramenta genérica."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

import bitrix24_mcp.tools as pacote_tools
from bitrix24_mcp.allowlist import METODOS_PERMITIDOS
from tests.conftest import conteudo

FERRAMENTAS_ESPERADAS = {
    "listar_contas",
    "listar_leads", "listar_negocios", "listar_contatos", "listar_empresas",
    "obter_lead", "obter_negocio", "obter_contato", "obter_empresa",
    "listar_campos", "listar_funis_e_etapas", "listar_status",
    "listar_smart_processes", "listar_itens_smart_process",
    "listar_atividades", "listar_usuarios", "contar",
    "listar_canais_abertos", "listar_atendimentos", "obter_conversa", "listar_conversas_do_registro",
    "listar_chamadas", "obter_transcricao_chamada", "listar_comentarios_timeline",
    "analisar_mensagens_whatsapp", "listar_historico_etapas",
}

# Argumentos mínimos para exercitar cada ferramenta.
ARGUMENTOS = {
    "listar_contas": {},
    "obter_lead": {"id": 1}, "obter_negocio": {"id": 1}, "obter_contato": {"id": 1}, "obter_empresa": {"id": 1},
    "listar_campos": {"entidade": "lead"},
    "listar_status": {"entity_id": "SOURCE"},
    "listar_itens_smart_process": {"entity_type_id": 1036},
    "contar": {"entidade": "lead"},
    "listar_atendimentos": {"data_inicio": "2026-11-01", "data_fim": "2026-11-30"},
    "obter_conversa": {"sessao_id": 33},
    "listar_conversas_do_registro": {"entidade": "lead", "id": 55},
    "obter_transcricao_chamada": {"atividade_id": 300},
    "listar_comentarios_timeline": {"entidade": "negocio", "id": 10},
    "analisar_mensagens_whatsapp": {"entidade": "lead"},
    "listar_historico_etapas": {"entidade": "lead"},
}

RE_METODO = re.compile(
    r"^(crm|user|tasks|batch|im|imopenlines|imconnector|voximplant|telephony|disk|event|bizproc|department|catalog|"
    r"sale|lists|entity|calendar|messageservice)(\.[A-Za-z0-9_]+)+$"
)


def test_conjunto_de_ferramentas(servidor):
    mcp, _ = servidor
    nomes = {t.name for t in mcp._tool_manager.list_tools()}
    assert nomes == FERRAMENTAS_ESPERADAS


def test_nao_existe_ferramenta_generica(servidor):
    mcp, _ = servidor
    for tool in mcp._tool_manager.list_tools():
        props = set(tool.parameters.get("properties", {}))
        assert not props & {"metodo", "method", "endpoint", "url", "cmd", "comando"}, tool.name
        assert not re.search(r"(chamar|executar|call|raw|generic)", tool.name), tool.name


def test_varredura_estatica_metodos_no_codigo_das_ferramentas():
    """Todo literal com cara de método REST no código das ferramentas está na allowlist."""
    encontrados: set[str] = set()
    for arquivo in Path(pacote_tools.__file__).parent.glob("*.py"):
        arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
        for no in ast.walk(arvore):
            if isinstance(no, ast.Constant) and isinstance(no.value, str):
                valor = no.value.strip()
                if "." in valor and RE_METODO.match(valor):
                    encontrados.add(valor)
    assert encontrados, "a varredura deveria encontrar os métodos usados"
    fora = encontrados - METODOS_PERMITIDOS
    assert not fora, f"métodos fora da allowlist no código das ferramentas: {fora}"


@pytest.mark.parametrize("nome", sorted(FERRAMENTAS_ESPERADAS))
async def test_execucao_de_cada_ferramenta_so_usa_metodos_permitidos(servidor, fake, nome):
    mcp, _ = servidor
    args = dict(ARGUMENTOS.get(nome, {}))
    if nome != "listar_contas":
        args["conta"] = "conta1"
    resultado = await mcp.call_tool(nome, args)
    assert not resultado.is_error, resultado
    dados = conteudo(resultado)
    if nome != "listar_contas":
        assert dados["conta"] == {"alias": "conta1", "nome": "Portal 1"}
        assert fake.chamadas, "a ferramenta deveria consultar o Bitrix"
    executados = set(fake.metodos_executados) | {m for _, m, _ in fake.chamadas}
    assert executados <= METODOS_PERMITIDOS, executados - METODOS_PERMITIDOS


async def test_todas_as_ferramentas_marcadas_somente_leitura(servidor):
    mcp, _ = servidor
    for tool in mcp._tool_manager.list_tools():
        assert tool.annotations is not None and tool.annotations.read_only_hint is True, tool.name
        assert tool.annotations.destructive_hint is False, tool.name


async def test_docstring_exige_conta(servidor):
    mcp, _ = servidor
    prefixo = "Requer `conta`. Se o usuário não indicou claramente qual conta Bitrix24 usar, PERGUNTE antes de chamar"
    for tool in mcp._tool_manager.list_tools():
        if tool.name == "listar_contas":
            assert "mostre as opções e peça que ele escolha" in tool.description
        else:
            assert tool.description.startswith(prefixo), tool.name


async def test_listar_campos_traz_titulo_amigavel_de_uf(servidor):
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("listar_campos", {"conta": "conta1", "entidade": "lead"}))
    por_codigo = {c["codigo"]: c for c in dados["campos"]}
    assert por_codigo["UF_CRM_1700"]["titulo"] == "Segmento"
    assert por_codigo["UF_CRM_1700"]["opcoes"] == [{"id": "1", "valor": "Varejo"}]
    assert por_codigo["SOURCE_ID"]["tipo_status"] == "SOURCE"
    assert por_codigo["PHONE"]["oculto"] is True


async def test_funis_e_etapas_legiveis(servidor, fake):
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("listar_funis_e_etapas", {"conta": "conta1"}))
    funis = {f["id"]: f for f in dados["funis"]}
    assert funis[0]["padrao"] is True
    assert funis[3]["etapas"][1] == {"codigo": "C3:WON", "nome": "Ganho", "ordem": 20, "semantica": "ganho"}
    assert funis[0]["etapas"][0]["semantica"] == "em_andamento"
    # etapas buscadas num único batch com ENTITY_ID por funil
    assert [m for _, m, _ in fake.chamadas] == ["crm.category.list", "batch"]
    cmds = fake.chamadas[1][2]["cmd"]
    assert "DEAL_STAGE_3" in json.dumps(cmds) and "filter%5BENTITY_ID%5D=DEAL_STAGE&" in cmds["c0"] + "&"


async def test_listar_usuarios_retorna_somente_campos_permitidos(servidor):
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("listar_usuarios", {"conta": "conta1"}))
    assert dados["registros"][0] == {
        "id": "1", "nome": "Fulano", "sobrenome": "de Tal", "email_corporativo": "fulano@example.com", "departamento_ids": [1],
    }


async def test_listar_atividades_mascara_telefone_no_assunto(servidor, fake):
    fake.handlers["crm.activity.list"] = lambda p: {"result": [
        {"ID": "1", "SUBJECT": "Feita para +55 11 90000-0000", "PROVIDER_ID": "VOXIMPLANT_CALL"}], "total": 1}
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("listar_atividades", {"conta": "conta1"}))
    assert dados["registros"][0]["SUBJECT"] == "Feita para [TELEFONE]"


async def test_listar_e_obter_trazem_nome_do_responsavel(servidor, fake):
    fake.handlers["crm.lead.list"] = lambda p: {"result": [
        {"ID": "1", "ASSIGNED_BY_ID": "7"}, {"ID": "2", "ASSIGNED_BY_ID": "7"}, {"ID": "3", "ASSIGNED_BY_ID": None}],
        "total": 3}
    fake.handlers["crm.deal.get"] = lambda p: {"result": {"ID": "9", "ASSIGNED_BY_ID": "8"}}
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("listar_leads", {"conta": "conta1"}))
    assert [r.get("ASSIGNED_BY_NOME") for r in dados["registros"]] == ["Fulano de Tal", "Fulano de Tal", None]
    # um único batch de user.get, só com IDs distintos
    lotes = [p for _, m, p in fake.chamadas if m == "batch"]
    assert len(lotes) == 1 and list(lotes[0]["cmd"]) == ["u7"]
    dados = conteudo(await mcp.call_tool("obter_negocio", {"conta": "conta1", "id": 9}))
    assert dados["registro"]["ASSIGNED_BY_NOME"] == "Fulano de Tal"


async def test_listar_sem_responsavel_nao_consulta_usuarios(servidor, fake):
    fake.handlers["crm.lead.list"] = lambda p: {"result": [{"ID": "1", "TITLE": "x"}], "total": 1}
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("listar_leads", {"conta": "conta1", "campos": ["ID", "TITLE"]}))
    assert "ASSIGNED_BY_NOME" not in dados["registros"][0]
    assert all(m != "batch" for _, m, _ in fake.chamadas)
