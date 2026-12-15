"""Carregamento e validação da configuração (variáveis de ambiente).

As variáveis são injetadas pelo Docker (``--env-file``); o código NÃO lê arquivos .env.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

ALIAS_TODAS = "todas"
_RE_ALIAS = re.compile(r"^[a-z0-9][a-z0-9_]{0,31}$")
_RE_WEBHOOK = re.compile(r"^https://[A-Za-z0-9.-]+\.[A-Za-z]{2,}/rest/\d+/[A-Za-z0-9_]+/?$")

PADRAO_MAX_REGISTROS = 500
PADRAO_CAMPOS_OCULTOS = "PHONE,EMAIL"


@dataclass(frozen=True)
class Conta:
    alias: str
    nome: str
    descricao: str
    webhook: str = field(repr=False)  # nunca aparece em repr/logs

    def publico(self) -> dict[str, str]:
        """Dados seguros para expor ao modelo (sem webhook)."""
        return {"alias": self.alias, "nome": self.nome, "descricao": self.descricao}

    def identificacao(self) -> dict[str, str]:
        return {"alias": self.alias, "nome": self.nome}


@dataclass(frozen=True)
class Configuracao:
    contas: tuple[Conta, ...]
    max_registros: int
    campos_ocultos: tuple[str, ...]
    log_level: str
    mascarar_texto: bool = True


def _var_conta(alias: str, sufixo: str) -> str:
    return f"BITRIX_{alias.upper()}_{sufixo}"


def _texto(env: Mapping[str, str], nome: str) -> str:
    """Valor da variável sem espaços; um placeholder ${...} que o host não substituiu conta como vazio."""
    valor = (env.get(nome) or "").strip()
    return "" if "${" in valor else valor


def carregar_contas(env: Mapping[str, str]) -> tuple[Conta, ...]:
    """Lê BITRIX_CONTAS e os blocos BITRIX_<ALIAS>_*. Contas inválidas são ignoradas
    (com log de erro em stderr) sem impedir o carregamento das demais."""
    bruto = env.get("BITRIX_CONTAS", "")
    aliases = [a.strip() for a in bruto.split(",") if a.strip()]
    if not aliases:
        logger.error("BITRIX_CONTAS não definida ou vazia: nenhuma conta Bitrix24 configurada.")
        return ()

    contas: list[Conta] = []
    vistos: set[str] = set()
    for alias in aliases:
        if not _RE_ALIAS.match(alias):
            logger.error(
                "Conta '%s' ignorada: alias deve ser curto, minúsculo, sem espaços "
                "(letras, números e _).",
                alias,
            )
            continue
        if alias == ALIAS_TODAS:
            logger.error("Conta '%s' ignorada: 'todas' é um alias reservado.", alias)
            continue
        if alias in vistos:
            logger.error("Conta '%s' ignorada: alias duplicado em BITRIX_CONTAS.", alias)
            continue
        vistos.add(alias)

        webhook = _texto(env, _var_conta(alias, "WEBHOOK"))
        if not webhook:
            logger.error("Conta '%s' ignorada: %s ausente.", alias, _var_conta(alias, "WEBHOOK"))
            continue
        if not _RE_WEBHOOK.match(webhook):
            # Não registrar o valor (contém o token).
            logger.error(
                "Conta '%s' ignorada: %s fora do formato esperado (https, domínio, /rest/, ID numérico e token; veja .env.example).",
                alias,
                _var_conta(alias, "WEBHOOK"),
            )
            continue
        if not webhook.endswith("/"):
            webhook += "/"

        nome = _texto(env, _var_conta(alias, "NOME"))
        if not nome:
            logger.warning("Conta '%s': %s ausente; usando o alias como nome.", alias, _var_conta(alias, "NOME"))
            nome = alias
        descricao = _texto(env, _var_conta(alias, "DESCRICAO"))
        contas.append(Conta(alias=alias, nome=nome, descricao=descricao, webhook=webhook))

    logger.info("Contas Bitrix24 carregadas: %s", ", ".join(c.alias for c in contas) or "(nenhuma)")
    return tuple(contas)


def _int_positivo(valor: str | None, padrao: int, nome: str) -> int:
    if valor is None or not valor.strip():
        return padrao
    try:
        numero = int(valor)
        if numero <= 0:
            raise ValueError
        return numero
    except ValueError:
        logger.warning("%s inválido (%r); usando padrão %d.", nome, valor, padrao)
        return padrao


def carregar_configuracao(env: Mapping[str, str] | None = None) -> Configuracao:
    env = os.environ if env is None else env
    campos = env.get("CAMPOS_OCULTOS", PADRAO_CAMPOS_OCULTOS)
    return Configuracao(
        contas=carregar_contas(env),
        max_registros=_int_positivo(env.get("MAX_REGISTROS"), PADRAO_MAX_REGISTROS, "MAX_REGISTROS"),
        campos_ocultos=tuple(c.strip() for c in campos.split(",") if c.strip()),
        log_level=(env.get("LOG_LEVEL") or "INFO").strip().upper(),
        mascarar_texto=(env.get("MASCARAR_DADOS_EM_TEXTO") or "true").strip().lower() not in ("false", "0", "nao", "não", "n", "no"),
    )
