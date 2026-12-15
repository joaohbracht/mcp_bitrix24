"""Registry/factory de clientes Bitrix24: um cliente isolado por conta (alias)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx

from bitrix24_mcp.client import BitrixClient
from bitrix24_mcp.config import ALIAS_TODAS, Configuracao, Conta
from bitrix24_mcp.sanitize import Sanitizador, mascarar_dados_em_texto


class ContaInvalidaError(ValueError):
    """Conta ausente, vazia, inexistente ou não permitida para a ferramenta."""


class RegistroContas:
    def __init__(
        self,
        config: Configuracao,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        fabrica_cliente: Callable[..., BitrixClient] | None = None,
        **opcoes_cliente: Any,
    ):
        self.config = config
        self.sanitizador = Sanitizador(config.campos_ocultos)
        fabrica = fabrica_cliente or BitrixClient
        self._contas: dict[str, Conta] = {c.alias: c for c in config.contas}
        self._clientes: dict[str, BitrixClient] = {
            c.alias: fabrica(c, max_registros=config.max_registros, transport=transport, **opcoes_cliente)
            for c in config.contas
        }

    def texto(self, valor: Any) -> Any:
        """Aplica a máscara de dados pessoais em texto livre, se habilitada."""
        return mascarar_dados_em_texto(valor) if self.config.mascarar_texto else valor

    @property
    def aliases(self) -> list[str]:
        return list(self._contas)

    @property
    def contas(self) -> list[Conta]:
        return list(self._contas.values())

    @property
    def conta_unica(self) -> bool:
        """Só um portal configurado (caso da extensão .mcpb): `conta` passa a ser opcional."""
        return len(self._contas) == 1

    def cliente(self, alias: str) -> BitrixClient:
        return self._clientes[alias]

    def descrever_disponiveis(self) -> str:
        if not self._contas:
            return "Nenhuma conta Bitrix24 está configurada no servidor."
        itens = "; ".join(f"'{c.alias}' ({c.nome})" for c in self._contas.values())
        return f"Contas disponíveis: {itens}."

    def resolver(
        self, conta: Any, *, permitir_todas: bool = False, ferramentas_com_todas: tuple[str, ...] = ()
    ) -> list[Conta]:
        """Valida o parâmetro ``conta`` SEM fazer nenhuma requisição."""
        orientacao = " Confirme com o usuário qual conta Bitrix24 deve ser consultada."
        if conta is None or (isinstance(conta, str) and not conta.strip()):
            if self.conta_unica:
                return self.contas
            raise ContaInvalidaError(
                "O parâmetro 'conta' é obrigatório. " + self.descrever_disponiveis() + orientacao
            )
        if not isinstance(conta, str):
            raise ContaInvalidaError("O parâmetro 'conta' deve ser texto. " + self.descrever_disponiveis() + orientacao)
        alias = conta.strip().lower()
        if alias == ALIAS_TODAS:
            if not permitir_todas:
                raise ContaInvalidaError(
                    "conta='todas' só é aceita nas ferramentas "
                    + ", ".join(f"'{f}'" for f in ferramentas_com_todas)
                    + ". "
                    "Esta ferramenta consulta uma conta por vez. " + self.descrever_disponiveis() + orientacao
                )
            if not self._contas:
                raise ContaInvalidaError(self.descrever_disponiveis())
            return self.contas
        if alias not in self._contas:
            raise ContaInvalidaError(
                f"Conta '{conta}' não existe. " + self.descrever_disponiveis() + orientacao
            )
        return [self._contas[alias]]

    async def aclose(self) -> None:
        for cliente in self._clientes.values():
            await cliente.aclose()
