"""Histórico de etapas (crm.stagehistory.list)."""

from __future__ import annotations

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from tests.conftest import conteudo


def evento_lead(i, owner, tipo, etapa, sem="P", dia=3):
    return {"ID": str(i), "TYPE_ID": str(tipo), "OWNER_ID": str(owner),
            "CREATED_TIME": f"2026-11-{dia:02d}T10:00:00+03:00", "STATUS_ID": etapa, "STATUS_SEMANTIC_ID": sem}


@pytest.fixture
def fake_hist(fake):
    eventos = (
        [evento_lead(i, 100 + i, 1, "NEW") for i in range(1, 61)]  # 60 criações
        + [evento_lead(61, 101, 2, "IN_PROCESS"), evento_lead(62, 101, 3, "CONVERTED", "S", 10),
           evento_lead(63, 102, 3, "CONVERTED", "S", 11), evento_lead(64, 103, 3, "JUNK", "F", 12)]
    )

    def historico(params):
        maior = int(params["filter"].get(">ID", 0))
        itens = [e for e in eventos if int(e["ID"]) > maior][:50]
        return {"result": {"items": itens}}

    def status(params):
        return {"result": [{"ENTITY_ID": "STATUS", "STATUS_ID": "CONVERTED", "NAME": "Reunião Agendada"},
                           {"ENTITY_ID": "STATUS", "STATUS_ID": "NEW", "NAME": "Novo Lead"},
                           {"ENTITY_ID": "DEAL_STAGE", "STATUS_ID": "NEW", "NAME": "Demonstração Agendada"}], "total": 3}

    fake.handlers["crm.stagehistory.list"] = historico
    fake.handlers["crm.status.list"] = status
    return fake


async def test_historico_pagina_por_id_e_agrega(servidor, fake_hist):
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("listar_historico_etapas", {
        "conta": "conta1", "entidade": "lead", "data_inicio": "2026-11-01", "data_fim": "2026-11-30", "limite": 10}))
    chamadas = [p for _, m, p in fake_hist.chamadas if m == "crm.stagehistory.list"]
    assert [c["filter"][">ID"] for c in chamadas] == [0, 50]
    assert all(c["start"] == -1 and c["entityTypeId"] == 1 and c["order"] == {"ID": "ASC"} for c in chamadas)
    assert chamadas[0]["filter"][">=CREATED_TIME"] == "2026-11-01T00:00:00-03:00"
    assert chamadas[0]["filter"]["<CREATED_TIME"] == "2026-12-01T00:00:00-03:00"

    assert dados["total_eventos"] == 64 and len(dados["eventos"]) == 10 and "limitados a 10 de 64" in dados["aviso"]
    assert dados["por_tipo"] == {"criacao": 60, "mudanca": 1, "mudanca_final": 3}
    etapas = {e["etapa"]: e for e in dados["por_etapa"]}
    assert etapas["CONVERTED"] == {"etapa": "CONVERTED", "etapa_nome": "Reunião Agendada", "semantica": "ganho",
                                   "entradas": 2, "registros": 2}
    assert etapas["NEW"]["etapa_nome"] == "Novo Lead" and etapas["NEW"]["registros"] == 60
    assert dados["eventos"][0] == {"id": "1", "registro_id": "101", "data": "2026-11-03T10:00:00+03:00",
                                   "tipo": "criacao", "etapa": "NEW", "etapa_nome": "Novo Lead", "semantica": "em_andamento"}


async def test_historico_negocio_filtros_e_nomes_por_funil(servidor, fake):
    def historico(params):
        return {"result": {"items": [{"ID": "5", "TYPE_ID": "1", "OWNER_ID": "7", "CREATED_TIME": "2026-11-05T10:00:00+03:00",
                                      "STAGE_ID": "NEW", "STAGE_SEMANTIC_ID": "P", "CATEGORY_ID": "0"}]}}

    def status(params):
        return {"result": [{"ENTITY_ID": "STATUS", "STATUS_ID": "NEW", "NAME": "Novo Lead"},
                           {"ENTITY_ID": "DEAL_STAGE", "STATUS_ID": "NEW", "NAME": "Demonstração Agendada"}], "total": 2}

    fake.handlers["crm.stagehistory.list"] = historico
    fake.handlers["crm.status.list"] = status
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("listar_historico_etapas", {
        "conta": "conta1", "entidade": "negocio", "registro_ids": [7, 8], "etapa": "WON", "funil_id": 0,
        "tipo": "mudanca_final"}))
    params = fake.chamadas[0][2]
    assert params["entityTypeId"] == 2
    assert params["filter"] == {"@OWNER_ID": [7, 8], "STAGE_ID": "WON", "CATEGORY_ID": 0, "TYPE_ID": 3, ">ID": 0}
    assert "STAGE_ID" in params["select"] and "CATEGORY_ID" in params["select"]
    assert dados["eventos"][0]["etapa_nome"] == "Demonstração Agendada"  # DEAL_STAGE, não o NEW do lead
    assert dados["eventos"][0]["funil_id"] == "0"


@pytest.mark.parametrize("args,erro", [
    ({"entidade": "lead", "registro_ids": list(range(1, 52))}, "no máximo 50"),
    ({"entidade": "lead", "funil_id": 8}, "só se aplica a negócios"),
])
async def test_historico_valida_sem_requisicao(servidor, fake, args, erro):
    mcp, _ = servidor
    with pytest.raises(ToolError, match=erro):
        await mcp.call_tool("listar_historico_etapas", {"conta": "conta1", **args})
    assert fake.chamadas == []
