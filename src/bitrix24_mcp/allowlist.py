"""Allowlist de métodos REST do Bitrix24 permitidos (somente leitura).

Defesa em profundidade:
1. Só métodos explicitamente listados em ``METODOS_PERMITIDOS`` podem ser chamados.
2. Mesmo que alguém adicione por engano um método de escrita à allowlist, qualquer
   nome que contenha um dos termos de ``TERMOS_PROIBIDOS`` é rejeitado.
3. O método ``batch`` só é aceito se TODOS os comandos internos também passarem
   pelas regras 1 e 2 (e nenhum deles for outro ``batch``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

METODOS_PERMITIDOS: frozenset[str] = frozenset(
    {
        "crm.lead.list",
        "crm.lead.get",
        "crm.lead.fields",
        "crm.deal.list",
        "crm.deal.get",
        "crm.deal.fields",
        "crm.contact.list",
        "crm.contact.get",
        "crm.contact.fields",
        "crm.company.list",
        "crm.company.get",
        "crm.company.fields",
        "crm.item.list",
        "crm.item.get",
        "crm.item.fields",
        "crm.type.list",
        "crm.category.list",
        "crm.status.list",
        "crm.activity.list",
        "user.get",
        # Conversas (Canais Abertos / Open Channels) — escopo imopenlines
        "imopenlines.config.list.get",
        "imopenlines.v2.Session.list",
        "imopenlines.session.history.get",
        "imopenlines.crm.chat.get",
        # Telefonia — escopo telephony / transcrição — escopo crm
        "voximplant.statistic.get",
        "crm.activity.call.getTranscript",
        # Comentários da timeline do CRM
        "crm.timeline.comment.list",
        # Histórico de etapas (evolução no funil) de leads, negócios e itens
        "crm.stagehistory.list",
        "batch",
    }
)

TERMOS_PROIBIDOS: tuple[str, ...] = (
    "add",
    "update",
    "delete",
    "set",
    "bind",
    "unbind",
    "start",
    "complete",
    "send",
    "import",
    "attach",
)

MAX_COMANDOS_BATCH = 50


def _permitidos_normalizados() -> frozenset[str]:
    # Nomes de métodos REST do Bitrix24 não diferenciam maiúsculas; compara-se em minúsculas.
    return frozenset(m.lower() for m in METODOS_PERMITIDOS)


class MetodoNaoPermitidoError(PermissionError):
    """Tentativa de chamar um método REST fora da política somente leitura."""


def contem_termo_proibido(metodo: str) -> str | None:
    """Retorna o termo proibido encontrado no nome do método (ou None)."""
    nome = metodo.lower()
    for termo in TERMOS_PROIBIDOS:
        if termo in nome:
            return termo
    return None


def validar_metodo(metodo: str) -> str:
    """Valida um método isolado. Levanta ``MetodoNaoPermitidoError`` se não permitido.

    Retorna o nome com a grafia original (ex.: ``imopenlines.v2.Session.list``)."""
    if not isinstance(metodo, str) or not metodo.strip():
        raise MetodoNaoPermitidoError("Nome de método REST vazio ou inválido.")
    nome = metodo.strip()
    termo = contem_termo_proibido(nome)
    if termo is not None:
        raise MetodoNaoPermitidoError(
            f"Método '{metodo}' bloqueado: contém o termo de escrita '{termo}'. "
            "Este servidor é somente leitura."
        )
    if nome.lower() not in _permitidos_normalizados():
        raise MetodoNaoPermitidoError(
            f"Método '{metodo}' não está na allowlist de métodos somente leitura."
        )
    return nome


def metodo_do_comando_batch(comando: Any) -> str:
    """Extrai o nome do método de um comando de batch ('metodo?param=...')."""
    if not isinstance(comando, str):
        raise MetodoNaoPermitidoError("Comando de batch deve ser uma string 'metodo?parametros'.")
    return comando.split("?", 1)[0].strip()


def validar_batch(cmd: Mapping[str, Any]) -> None:
    """Valida cada comando de um batch contra a allowlist."""
    if not isinstance(cmd, Mapping) or not cmd:
        raise MetodoNaoPermitidoError("Batch sem comandos.")
    if len(cmd) > MAX_COMANDOS_BATCH:
        raise MetodoNaoPermitidoError(
            f"Batch com {len(cmd)} comandos excede o máximo de {MAX_COMANDOS_BATCH}."
        )
    for chave, comando in cmd.items():
        metodo = validar_metodo(metodo_do_comando_batch(comando))
        if metodo.lower() == "batch":
            raise MetodoNaoPermitidoError(f"Comando '{chave}': batch aninhado não é permitido.")
