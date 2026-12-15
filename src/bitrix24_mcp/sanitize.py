"""Remoção de campos sensíveis (CAMPOS_OCULTOS) e mascaramento de segredos."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

# /rest/<id>/<token> em qualquer URL de webhook
_RE_WEBHOOK = re.compile(r"(/rest/)[^/\s\"']+/[^/\s\"']+", re.IGNORECASE)
_RE_URL_WEBHOOK = re.compile(r"https?://[^\s\"']*/rest/[^\s\"']*", re.IGNORECASE)


def normalizar_nome_campo(nome: str) -> str:
    """Normaliza o nome de um campo para comparação.

    Ignora maiúsculas/minúsculas e sublinhados, de modo que ``UF_CRM_1700000000``
    (crm.lead.list) e ``ufCrm_1700000000`` (crm.item.list, camelCase) coincidam.
    """
    return nome.replace("_", "").upper()


class Sanitizador:
    """Remove recursivamente campos ocultos de qualquer estrutura de resposta."""

    def __init__(self, campos_ocultos: Iterable[str]):
        self.campos_ocultos: frozenset[str] = frozenset(
            normalizar_nome_campo(c.strip()) for c in campos_ocultos if c and c.strip()
        )

    def eh_oculto(self, nome: str) -> bool:
        return isinstance(nome, str) and normalizar_nome_campo(nome) in self.campos_ocultos

    def limpar(self, dados: Any) -> Any:
        if isinstance(dados, dict):
            return {k: self.limpar(v) for k, v in dados.items() if not self.eh_oculto(k)}
        if isinstance(dados, list):
            return [self.limpar(item) for item in dados]
        if isinstance(dados, tuple):
            return [self.limpar(item) for item in dados]
        return dados

    def filtrar_select(self, campos: list[str] | None) -> list[str] | None:
        """Remove campos ocultos de uma lista ``select`` (evita até baixá-los)."""
        if campos is None:
            return None
        return [c for c in campos if not self.eh_oculto(c)]


def mascarar_segredos(texto: str) -> str:
    """Mascara qualquer URL de webhook / token presente em um texto."""
    if not texto:
        return texto
    texto = _RE_URL_WEBHOOK.sub("https://***/rest/***/***/", texto)
    return _RE_WEBHOOK.sub(r"\1***/***", texto)


# ----------------------------------------------------------------- texto livre
# Mensagens de WhatsApp, transcrições e comentários trazem dados pessoais no próprio
# texto, que CAMPOS_OCULTOS (por nome de campo) não alcança.
_RE_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_RE_CPF = re.compile(r"(?<!\d)\d{3}\.?\d{3}\.?\d{3}-?\d{2}(?!\d)")
_RE_TELEFONE = re.compile(r"(?<![\w])(?:\+?55[\s.-]?)?\(?\d{2}\)?[\s.-]?9?\d{4}[\s.-]?\d{4}(?!\d)")


# Telefones internacionais (ex.: +1 415 555 0100, 442079460000): sequência de dígitos com
# separadores comuns, com 10 a 15 dígitos no total. Datas (AAAA-MM-DD) não são tocadas.
_RE_TELEFONE_INTL = re.compile(r"(?<![\w+(])(?:\+|\()?\d[\d\s().-]{6,}\d(?![\w])")
_RE_DATA = re.compile(r"\d{4}-\d{2}-\d{2}")


def _mascarar_telefone_intl(m: re.Match[str]) -> str:
    trecho = m.group(0)
    digitos = sum(c.isdigit() for c in trecho)
    if 10 <= digitos <= 15 and not _RE_DATA.search(trecho):
        return "[TELEFONE]"
    return trecho


def mascarar_dados_em_texto(texto: str | None) -> str | None:
    """Substitui e-mails, CPFs e telefones (brasileiros e internacionais) por marcadores."""
    if not texto or not isinstance(texto, str):
        return texto
    texto = _RE_EMAIL.sub("[EMAIL]", texto)
    texto = _RE_CPF.sub("[CPF]", texto)
    texto = _RE_TELEFONE_INTL.sub(_mascarar_telefone_intl, texto)
    return _RE_TELEFONE.sub("[TELEFONE]", texto)
