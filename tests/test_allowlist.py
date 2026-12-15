"""Prova de que métodos de escrita são bloqueados antes de qualquer requisição."""

from __future__ import annotations

import pytest

from bitrix24_mcp import allowlist
from bitrix24_mcp.allowlist import (
    METODOS_PERMITIDOS,
    MetodoNaoPermitidoError,
    validar_batch,
    validar_metodo,
)
from bitrix24_mcp.client import BitrixClient
from bitrix24_mcp.config import Conta

METODOS_ESCRITA = [
    "crm.lead.add",
    "crm.lead.update",
    "crm.lead.delete",
    "crm.deal.add",
    "crm.deal.update",
    "crm.contact.delete",
    "crm.company.update",
    "crm.item.add",
    "crm.item.update",
    "crm.item.delete",
    "crm.activity.add",
    "crm.activity.complete",
    "crm.lead.userfield.add",
    "crm.timeline.bindings.bind",
    "crm.timeline.bindings.unbind",
    "crm.deal.contact.items.set",
    "crm.item.import",
    "user.add",
    "user.update",
    "tasks.task.add",
    "tasks.task.update",
    "tasks.task.delete",
    "tasks.task.start",
    "tasks.task.complete",
    "im.message.add",
    "imbot.message.send",
    "disk.folder.uploadfile.attach",
    "event.bind",
    "event.unbind",
    "bizproc.workflow.start",
    "CRM.LEAD.ADD",  # maiúsculas também
]


@pytest.mark.parametrize("metodo", sorted(METODOS_PERMITIDOS))
def test_metodos_da_allowlist_sao_aceitos(metodo):
    assert validar_metodo(metodo) == metodo


def test_nenhum_metodo_da_allowlist_contem_termo_proibido():
    for metodo in METODOS_PERMITIDOS:
        assert allowlist.contem_termo_proibido(metodo) is None, metodo


@pytest.mark.parametrize("metodo", METODOS_ESCRITA)
def test_metodos_de_escrita_sao_bloqueados(metodo):
    with pytest.raises(MetodoNaoPermitidoError):
        validar_metodo(metodo)


@pytest.mark.parametrize("metodo", ["crm.lead.add", "crm.deal.update", "tasks.task.complete", "event.bind"])
def test_termo_proibido_bloqueia_mesmo_se_colocado_na_allowlist(monkeypatch, metodo):
    monkeypatch.setattr(allowlist, "METODOS_PERMITIDOS", METODOS_PERMITIDOS | {metodo})
    with pytest.raises(MetodoNaoPermitidoError, match="termo de escrita"):
        validar_metodo(metodo)


@pytest.mark.parametrize("metodo", ["crm.quote.list", "department.get", "app.info", "profile", "", "   "])
def test_metodos_fora_da_allowlist_sao_bloqueados(metodo):
    with pytest.raises(MetodoNaoPermitidoError):
        validar_metodo(metodo)


def test_batch_valida_cada_comando():
    validar_batch({"a": "crm.lead.list?start=0", "b": "user.get"})
    with pytest.raises(MetodoNaoPermitidoError):
        validar_batch({"a": "crm.lead.list", "b": "crm.lead.delete?id=1"})
    with pytest.raises(MetodoNaoPermitidoError):
        validar_batch({"a": "crm.quote.list"})
    with pytest.raises(MetodoNaoPermitidoError, match="aninhado"):
        validar_batch({"a": "batch?cmd[x]=crm.lead.list"})
    with pytest.raises(MetodoNaoPermitidoError):
        validar_batch({f"c{i}": "crm.lead.list" for i in range(51)})
    with pytest.raises(MetodoNaoPermitidoError):
        validar_batch({})


def _cliente(fake):
    conta = Conta("conta1", "Portal 1", "", "https://portal1.bitrix24.com.br/rest/1/tok/")
    return BitrixClient(conta, max_registros=500, transport=fake.transport, intervalo_min=0)


@pytest.mark.parametrize("metodo", ["crm.lead.add", "crm.deal.update", "crm.quote.list", "tasks.task.complete"])
async def test_cliente_bloqueia_antes_de_qualquer_requisicao(fake, metodo):
    cli = _cliente(fake)
    with pytest.raises(MetodoNaoPermitidoError):
        await cli.call(metodo, {"fields": {"TITLE": "x"}})
    with pytest.raises(MetodoNaoPermitidoError):
        await cli.listar(metodo, {})
    assert fake.chamadas == []
    await cli.aclose()


async def test_cliente_bloqueia_batch_com_comando_de_escrita(fake):
    cli = _cliente(fake)
    with pytest.raises(MetodoNaoPermitidoError):
        await cli.call("batch", {"cmd": {"a": "crm.lead.list", "b": "crm.lead.add?fields[TITLE]=x"}})
    with pytest.raises(MetodoNaoPermitidoError):
        await cli.batch({"a": "crm.deal.delete?id=1"})
    with pytest.raises(MetodoNaoPermitidoError):
        await cli.call("batch", {})
    assert fake.chamadas == []
    await cli.aclose()
