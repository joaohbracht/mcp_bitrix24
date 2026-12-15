"""Fuso horário de referência configurável (FUSO_HORARIO)."""

from __future__ import annotations

from bitrix24_mcp.fuso import PADRAO_FUSO, fuso_padrao, nome_fuso
from bitrix24_mcp.tools._base import aplicar_periodo


def test_padrao_sao_paulo(monkeypatch):
    monkeypatch.delenv("FUSO_HORARIO", raising=False)
    assert nome_fuso() == PADRAO_FUSO
    filtro = aplicar_periodo(None, "DATE_CREATE", "2026-11-01", "2026-11-30")
    assert filtro == {">=DATE_CREATE": "2026-11-01T00:00:00-03:00", "<DATE_CREATE": "2026-12-01T00:00:00-03:00"}


def test_outro_fuso(monkeypatch):
    monkeypatch.setenv("FUSO_HORARIO", "Europe/Lisbon")
    filtro = aplicar_periodo(None, "DATE_CREATE", "2026-07-01", None)
    assert filtro == {">=DATE_CREATE": "2026-07-01T00:00:00+01:00"}


def test_fuso_invalido_ou_placeholder_usa_padrao(monkeypatch):
    monkeypatch.setenv("FUSO_HORARIO", "${user_config.fuso_horario}")
    assert nome_fuso() == PADRAO_FUSO
    monkeypatch.setenv("FUSO_HORARIO", "Lugar/Inexistente")
    assert str(fuso_padrao()) == PADRAO_FUSO


def test_data_com_fuso_explicito_e_respeitada(monkeypatch):
    monkeypatch.setenv("FUSO_HORARIO", "Asia/Tokyo")
    filtro = aplicar_periodo(None, "DATE_CREATE", "2026-11-01T08:00:00-03:00", None)
    assert filtro == {">=DATE_CREATE": "2026-11-01T08:00:00-03:00"}
