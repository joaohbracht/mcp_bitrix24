"""Paginação, batch, modo >ID, retry/backoff, rate limit, erros e timeout."""

from __future__ import annotations

import logging
import time

import httpx
import pytest

from bitrix24_mcp.client import BitrixClient, BitrixError, http_build_query
from bitrix24_mcp.config import Conta
from tests.conftest import FakeBitrix, conteudo

WEBHOOK = "https://portal1.bitrix24.com.br/rest/1/tokenSECRETO1aaaa/"


def cliente(transport, max_registros=500, intervalo_min=0.0):
    return BitrixClient(
        Conta("conta1", "Portal 1", "", WEBHOOK),
        max_registros=max_registros,
        transport=transport,
        intervalo_min=intervalo_min,
        backoff_base=0.0,
    )


def test_http_build_query_formato_php():
    qs = http_build_query({"filter": {">ID": 5, "ACTIVE": True}, "select": ["ID", "TITLE"], "start": 50})
    assert qs == "filter%5B%3EID%5D=5&filter%5BACTIVE%5D=Y&select%5B0%5D=ID&select%5B1%5D=TITLE&start=50"


async def test_paginacao_automatica_via_batch():
    fake = FakeBitrix(total=180)
    cli = cliente(fake.transport)
    res = await cli.listar("crm.lead.list", {"filter": {}}, limite=180, campo_id="ID")
    assert len(res.registros) == 180 and res.total == 180
    assert [r["ID"] for r in res.registros] == [str(i) for i in range(1, 181)]
    # 1 chamada direta + 1 batch com 3 páginas (start=50, 100, 150)
    assert [m for _, m, _ in fake.chamadas] == ["crm.lead.list", "batch"]
    assert len(fake.chamadas[1][2]["cmd"]) == 3


async def test_respeita_max_registros_e_informa_total():
    fake = FakeBitrix(total=1000)
    cli = cliente(fake.transport, max_registros=120)
    res = await cli.listar("crm.deal.list", {}, limite=5000, campo_id="ID")
    assert len(res.registros) == 120 and res.total == 1000


async def test_modo_id_com_start_menos_um_para_grandes_volumes():
    fake = FakeBitrix(total=2700)
    cli = cliente(fake.transport, max_registros=5000)
    res = await cli.listar("crm.lead.list", {"select": ["TITLE"]}, limite=2700, campo_id="ID")
    assert len(res.registros) == 2700 and res.total == 2700
    assert len({r["ID"] for r in res.registros}) == 2700
    primeira = fake.chamadas[0][2]
    assert primeira["order"] == {"ID": "ASC"} and "ID" in primeira["select"]
    seguintes = fake.chamadas[1:]
    assert seguintes and all(p["start"] == -1 and ">ID" in p["filter"] for _, _, p in seguintes)


async def test_retry_com_backoff_em_query_limit_exceeded():
    tentativas = []

    def handler(request):
        tentativas.append(1)
        if len(tentativas) < 3:
            return httpx.Response(503, json={"error": "QUERY_LIMIT_EXCEEDED", "error_description": "Too many requests"})
        return httpx.Response(200, json={"result": [], "total": 0})

    cli = cliente(httpx.MockTransport(handler))
    assert (await cli.call("crm.lead.list", {}))["total"] == 0
    assert len(tentativas) == 3


async def test_desiste_apos_tres_tentativas():
    tentativas = []

    def handler(request):
        tentativas.append(1)
        return httpx.Response(503, json={"error": "QUERY_LIMIT_EXCEEDED", "error_description": "Too many requests"})

    cli = cliente(httpx.MockTransport(handler))
    with pytest.raises(BitrixError, match="Limite de requisições"):
        await cli.call("crm.lead.list", {})
    assert len(tentativas) == 3


async def test_backoff_exponencial(monkeypatch):
    esperas = []

    async def falso_sleep(s):
        esperas.append(s)

    monkeypatch.setattr("bitrix24_mcp.client.asyncio.sleep", falso_sleep)
    cli = BitrixClient(
        Conta("conta1", "P", "", WEBHOOK), max_registros=10, intervalo_min=0, backoff_base=1.0,
        transport=httpx.MockTransport(lambda r: httpx.Response(503, json={"error": "QUERY_LIMIT_EXCEEDED"})),
    )
    with pytest.raises(BitrixError):
        await cli.call("crm.lead.list")
    assert esperas == [1.0, 2.0]


async def test_erro_bitrix_vira_mensagem_clara_sem_token():
    def handler(request):
        return httpx.Response(400, json={"error": "INVALID_FILTER", "error_description": f"Filtro ruim em {WEBHOOK}"})

    cli = cliente(httpx.MockTransport(handler))
    with pytest.raises(BitrixError) as exc:
        await cli.call("crm.lead.list", {})
    msg = str(exc.value)
    assert "INVALID_FILTER" in msg and "crm.lead.list" in msg
    assert "tokenSECRETO1aaaa" not in msg


async def test_timeout_sem_vazar_url():
    def handler(request):
        raise httpx.ReadTimeout(f"timeout em {request.url}", request=request)

    cli = cliente(httpx.MockTransport(handler))
    with pytest.raises(BitrixError, match="30s") as exc:
        await cli.call("crm.lead.list", {})
    assert "tokenSECRETO" not in str(exc.value) and exc.value.__cause__ is None


async def test_rate_limit_por_portal():
    fake = FakeBitrix(total=1)
    cli = cliente(fake.transport, intervalo_min=0.2)
    inicio = time.monotonic()
    for _ in range(3):
        await cli.call("crm.lead.list", {})
    assert time.monotonic() - inicio >= 0.39


async def test_rate_limit_independente_entre_contas():
    fake = FakeBitrix(total=1)
    a = cliente(fake.transport, intervalo_min=0.3)
    b = BitrixClient(Conta("conta2", "P2", "", "https://p2.bitrix24.com/rest/2/x/"), max_registros=10,
                     transport=fake.transport, intervalo_min=0.3)
    await a.call("crm.lead.list")
    inicio = time.monotonic()
    await b.call("crm.lead.list")  # não deve esperar pelo limite da conta A
    assert time.monotonic() - inicio < 0.2


async def test_logs_incluem_alias_e_nao_incluem_token(caplog):
    caplog.set_level(logging.DEBUG)
    fake = FakeBitrix(total=1)
    cli = cliente(fake.transport)
    await cli.call("crm.lead.list", {})
    registros = [r for r in caplog.records if r.name == "bitrix24_mcp.client"]
    assert registros and all(getattr(r, "conta", None) == "conta1" for r in registros)
    assert "tokenSECRETO1aaaa" not in caplog.text


async def test_aviso_de_truncamento_na_ferramenta(servidor, fake):
    fake.total = 1000
    mcp, _ = servidor
    dados = conteudo(await mcp.call_tool("listar_leads", {"conta": "conta1", "limite": 75}))
    assert dados["retornados"] == 75 and dados["total"] == 1000
    assert "75 de 1000" in dados["aviso"]


async def test_filtro_de_periodo(servidor, fake):
    mcp, _ = servidor
    await mcp.call_tool("listar_negocios", {"conta": "conta2", "data_inicio": "2026-11-01", "data_fim": "2026-11-30",
                                            "campo_data": "DATE_MODIFY", "filtro": {"STAGE_ID": "WON"}})
    filtro = fake.chamadas[0][2]["filter"]
    assert filtro == {"STAGE_ID": "WON", ">=DATE_MODIFY": "2026-11-01T00:00:00-03:00", "<DATE_MODIFY": "2026-12-01T00:00:00-03:00"}


async def test_data_invalida_gera_erro_claro_sem_requisicao(servidor, fake):
    from mcp.server.mcpserver.exceptions import ToolError

    mcp, _ = servidor
    with pytest.raises(ToolError, match="data_inicio inválida"):
        await mcp.call_tool("listar_leads", {"conta": "conta1", "data_inicio": "01/11/2026"})
    assert fake.chamadas == []


async def test_mascara_mesmo_se_httpx_for_reativado_em_debug(caplog):
    caplog.set_level(logging.DEBUG)
    logging.getLogger("httpx").setLevel(logging.DEBUG)
    try:
        fake = FakeBitrix(total=1)
        await cliente(fake.transport).call("crm.lead.list", {})
        assert any(r.name == "httpx" for r in caplog.records)
        assert "tokenSECRETO1aaaa" not in caplog.text
    finally:
        logging.getLogger("httpx").setLevel(logging.WARNING)


def test_periodo_usa_fuso_de_brasilia_por_padrao():
    from bitrix24_mcp.tools._base import aplicar_periodo
    assert aplicar_periodo(None, "DATE_CREATE", "2026-11-01", "2026-11-30") == {
        ">=DATE_CREATE": "2026-11-01T00:00:00-03:00", "<DATE_CREATE": "2026-12-01T00:00:00-03:00"}
    # hora sem fuso = Brasília; fuso explícito é respeitado
    assert aplicar_periodo(None, "X", "2026-11-01T08:00:00", "2026-11-02T10:00:00+03:00") == {
        ">=X": "2026-11-01T08:00:00-03:00", "<=X": "2026-11-02T10:00:00+03:00"}
