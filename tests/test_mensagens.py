"""Mensagens de WhatsApp registradas como comentário na timeline (padrão de alguns apps de WhatsApp do Marketplace)."""

from __future__ import annotations

import json
from urllib.parse import unquote

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bitrix24_mcp.tools.mensagens import agrupar_modelos, interpretar_comentario, normalizar_modelo
from tests.conftest import conteudo

TEMPLATE = (
    "Oi, {nome}! Tudo bem? \n\nSou a Fulana, da Empresa Exemplo, e recebi seu interesse em conhecer nossa plataforma."
    "\n\nTudo bem para você?"
)
FOLLOW = "Oi, {nome}!\n\nPassando rápido para saber se o tema ainda está no seu radar."


def comentario_whatsapp(texto: str, status: str = "Mensagem lida", usuario: int = 32, nome: str = "Usuário Exemplo",
                    direcao: str = "enviada") -> str:
    return (
        f"[img]https://apps.example.com/whatsapp.png[/img]<b>Mensagem {direcao} por WhatsApp</b>\n\n"
        f"De: +55 11 90000-0001\nPara: +55 11 90000-0002\nMensagem: {texto}\n\n"
        f"Enviado por: [url=https://portal.bitrix24.com.br/company/personal/user/{usuario}/]{nome}[/url]\n\n"
        f"Status: {status}"
    )


# Comentários por lead (IDs 1..3 do FakeBitrix).
COMENTARIOS = {
    1: [
        ("10", "2026-11-25T16:52:48+03:00", comentario_whatsapp(TEMPLATE.format(nome="Fulano"))),
        ("11", "2026-11-27T16:05:24+03:00", comentario_whatsapp(FOLLOW.format(nome="Fulano"), status="Mensagem entregue")),
        ("12", "2026-11-27T16:30:00+03:00", "[p]Ficha de apoio à reunião comercial[/p]"),
    ],
    2: [
        ("20", "2026-11-26T02:10:00+03:00", comentario_whatsapp(TEMPLATE.format(nome="Beltrano"), usuario=262,
                                                             nome="Operador Exemplo")),
    ],
    3: [],
}

# Atendimentos de WhatsApp (IMOPENLINES_SESSION) por lead.
ATENDIMENTOS = {
    1: [{"ID": "900", "CREATED": "2026-11-26T10:00:00+03:00", "DIRECTION": "1"}],  # depois do 1º envio
    2: [{"ID": "901", "CREATED": "2026-11-20T10:00:00+03:00", "DIRECTION": "1"}],  # antes do envio
}


@pytest.fixture
def fake_mensagens(fake):
    def comentarios(params):
        rid = int(params["filter"]["ENTITY_ID"])
        itens = [{"ID": i, "CREATED": d, "AUTHOR_ID": "1", "COMMENT": c} for i, d, c in COMENTARIOS.get(rid, [])]
        return {"result": itens, "total": len(itens)}

    def atividades(params):
        rid = int(params["filter"]["OWNER_ID"])
        itens = ATENDIMENTOS.get(rid, [])
        return {"result": itens, "total": len(itens)}

    fake.handlers["crm.timeline.comment.list"] = comentarios
    fake.handlers["crm.activity.list"] = atividades
    return fake


def test_interpretar_comentario_whatsapp():
    dados = interpretar_comentario(comentario_whatsapp(TEMPLATE.format(nome="Fulano")))
    assert dados["direcao"] == "enviada"
    assert dados["texto"].startswith("Oi, Fulano! Tudo bem?") and dados["texto"].endswith("Tudo bem para você?")
    assert dados["usuario_id"] == 32 and dados["usuario_nome"] == "Usuário Exemplo"
    assert dados["status"] == "Mensagem lida"
    assert interpretar_comentario("[p]Ficha de apoio[/p]") is None
    assert interpretar_comentario(None) is None


def test_interpretar_comentario_recebida_e_sem_link():
    texto = "<b>Mensagem recebida por WhatsApp</b>\n\nMensagem: Pode ser amanhã\n\nRecebido por: Fulano\n\nStatus: Recebida"
    dados = interpretar_comentario(texto)
    assert dados == {"direcao": "recebida", "texto": "Pode ser amanhã", "usuario_id": None,
                     "usuario_nome": "Fulano", "status": "Recebida"}


@pytest.mark.parametrize("a,b", [
    ("Oi, Fulano! Tudo bem?", "Oi, Beltrano! Tudo bem?"),
    ("Olá, Fulana ! Sou a Ciclana", "Olá, Beltrana! Sou a Ciclana"),
    ("Oi Ciclano, tudo bem?", "Oi Beltrano, tudo bem?"),
    ("Oi, Fulano! Fulano, vi seu interesse", "Oi, Beltrano! Beltrano, vi seu interesse"),
])
def test_normalizar_modelo_ignora_nome(a, b):
    texto_a, id_a = normalizar_modelo(a)
    texto_b, id_b = normalizar_modelo(b)
    assert id_a == id_b and texto_a == texto_b and "{nome}" in texto_a


def test_normalizar_modelo_distingue_textos():
    assert normalizar_modelo("Oi, Fulano! Texto A")[1] != normalizar_modelo("Oi, Fulano! Texto B")[1]


async def test_analisar_agrega_por_modelo_usuario_status_e_registro(servidor, fake_mensagens):
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("analisar_mensagens_whatsapp", {
        "conta": "conta1", "entidade": "lead", "data_inicio": "2026-11-01", "data_fim": "2026-11-30",
        "campos": ["STATUS_ID", "PHONE"], "incluir_por_registro": True, "incluir_mensagens_unicas": True}))

    assert dados["registros_analisados"] == 3 and dados["registros_com_envio"] == 2
    assert dados["mensagens"] == {"enviadas": 3, "recebidas": 0}
    assert dados["por_status"] == {"Mensagem lida": 2, "Mensagem entregue": 1}

    modelos = {m["texto"].split("\n")[0]: m for m in dados["por_modelo"]}
    template = dados["por_modelo"][0]
    assert template["enviadas"] == 2 and template["registros"] == 2 and template["tipo"] == "template_provavel"
    assert template["texto"].startswith("Oi, {nome}! Tudo bem?") and template["usuarios"] == [32, 262]
    assert template["primeira_em"] == "2026-11-25T16:52:48+03:00"
    assert len(modelos) == 2 and dados["por_modelo"][1]["tipo"] == "mensagem_unica"

    assert dados["por_usuario"][0] == {"usuario_id": 32, "nome": "Usuário Exemplo", "enviadas": 2, "registros": 1}
    # 26/11 02:10 (+03:00) = 25/11 20:10 em Brasília
    assert dados["por_dia"] == [{"dia": "2026-11-25", "enviadas": 2, "recebidas": 0},
                                {"dia": "2026-11-27", "enviadas": 1, "recebidas": 0}]

    regs = {r["id"]: r for r in dados["por_registro"]}
    assert set(regs) == {1, 2}
    assert regs[1]["enviadas"] == 2 and regs[1]["respondeu_apos_envio"] is True
    assert regs[1]["atendimentos_iniciados_pelo_cliente_apos_envio"] == 1
    assert regs[2]["respondeu_apos_envio"] is False and regs[2]["atendimentos_whatsapp"] == 1
    assert "STATUS_ID" in regs[1] and "PHONE" not in regs[1]  # campo oculto não é pedido nem exposto
    assert dados["respostas"]["registros_que_responderam_apos_envio"] == 1
    assert dados["respostas"]["taxa_resposta"] == 0.5

    corpo = json.dumps(dados, ensure_ascii=False)
    assert "90000" not in corpo and "Fulano" not in corpo and "Beltrano" not in corpo
    assert "mensagens_detalhe" not in dados
    assert dados["mensagens_unicas"]["grupos"] == 1 and dados["mensagens_unicas"]["enviadas"] == 1


async def test_analisar_padrao_resume_unicas_e_omite_por_registro(servidor, fake_mensagens):
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("analisar_mensagens_whatsapp", {"conta": "conta1", "entidade": "lead"}))
    assert [m["tipo"] for m in dados["por_modelo"]] == ["template_provavel"]
    assert dados["mensagens_unicas"]["por_status"] == {"Mensagem entregue": 1}
    assert "por_registro" not in dados


def test_agrupar_modelos_com_variaveis_no_meio():
    base = "Oi, {{nome}}! Sou {sdr}, da Empresa Exemplo! A campanha pode ser ótima para a/o {empresa} se preparar para 2027."
    textos = [base.format(sdr="Fulana", empresa="Loja Alfa"), base.format(sdr="Ciclana", empresa="Padaria Beta"),
              base.format(sdr="Fulana", empresa="Grupo Gama"), "Oi, {nome}! Texto completamente diferente deste aqui."]
    grupos, modelos = agrupar_modelos(textos)
    assert grupos == [0, 0, 0, 1]
    assert modelos[0] == "Oi, {nome}! Sou {var} da Empresa Exemplo! A campanha pode ser ótima para a/o {var} se preparar para 2027."
    assert modelos[1] == textos[3]


async def test_analisar_usa_batch_e_so_busca_atendimentos_de_quem_recebeu(servidor, fake_mensagens):
    mcp, _ = servidor
    await mcp.call_tool("analisar_mensagens_whatsapp", {"conta": "conta1", "entidade": "lead"})
    metodos_http = [m for _, m, _ in fake_mensagens.chamadas]
    assert metodos_http == ["crm.lead.list", "batch", "batch"]
    lead_list = fake_mensagens.chamadas[0][2]
    assert lead_list["select"] == ["ID"]
    batch_atend = {k: unquote(v) for k, v in fake_mensagens.chamadas[2][2]["cmd"].items()}
    assert sorted(batch_atend) == ["a1", "a2"]  # lead 3 não tem mensagem
    assert "filter[PROVIDER_ID]=IMOPENLINES_SESSION" in batch_atend["a1"]
    batch_coment = {k: unquote(v) for k, v in fake_mensagens.chamadas[1][2]["cmd"].items()}
    assert "filter[ENTITY_TYPE]=lead" in batch_coment["c1"]


async def test_analisar_negocio_usa_deal_e_owner_type_2(servidor, fake_mensagens):
    mcp, _ = servidor
    await mcp.call_tool("analisar_mensagens_whatsapp", {"conta": "conta1", "entidade": "negocio"})
    assert fake_mensagens.chamadas[0][1] == "crm.deal.list"
    assert "filter[ENTITY_TYPE]=deal" in unquote(fake_mensagens.chamadas[1][2]["cmd"]["c1"])
    assert "filter[OWNER_TYPE_ID]=2" in unquote(fake_mensagens.chamadas[2][2]["cmd"]["a1"])


async def test_analisar_filtra_mensagens_por_dia_e_detalha(servidor, fake_mensagens):
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("analisar_mensagens_whatsapp", {
        "conta": "conta1", "entidade": "lead", "mensagens_de": "2026-11-27", "incluir_mensagens": True}))
    assert dados["mensagens"]["enviadas"] == 1
    det = dados["mensagens_detalhe"]
    assert len(det) == 1 and det[0]["registro_id"] == 1 and det[0]["status"] == "Mensagem entregue"
    assert det[0]["texto"].startswith("Oi, {nome}!") and "De:" not in json.dumps(det)
    assert dados["criterio"]["mensagens_de"] == "2026-11-27"


async def test_analisar_avisa_quando_parcial(servidor, fake_mensagens):
    mcp, _ = servidor
    fake_mensagens.total = 120
    dados = conteudo(await mcp.call_tool("analisar_mensagens_whatsapp", {"conta": "conta1", "entidade": "lead",
                                                                        "limite": 60}))
    assert dados["registros_analisados"] == 60 and "Análise parcial: 60 de 120" in dados["aviso"]
    lotes = [p["cmd"] for _, m, p in fake_mensagens.chamadas
             if m == "batch" and next(iter(p["cmd"].values())).startswith("crm.timeline.comment.list")]
    assert [len(c) for c in lotes] == [50, 10]


async def test_analisar_valida_datas_sem_requisicao(servidor, fake_mensagens):
    mcp, _ = servidor
    with pytest.raises(ToolError, match="anterior"):
        await mcp.call_tool("analisar_mensagens_whatsapp", {"conta": "conta1", "entidade": "lead",
                                                            "mensagens_de": "2026-11-30", "mensagens_ate": "2026-11-01"})
    with pytest.raises(ToolError, match="inválida"):
        await mcp.call_tool("analisar_mensagens_whatsapp", {"conta": "conta1", "entidade": "lead",
                                                            "mensagens_de": "30/11/2026"})
    assert fake_mensagens.chamadas == []
