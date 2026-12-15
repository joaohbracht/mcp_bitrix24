"""Cliente HTTP somente leitura para a API REST do Bitrix24 (webhook de entrada).

Um cliente por conta/portal: rate limit, retry e logs independentes.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx

from bitrix24_mcp.allowlist import MAX_COMANDOS_BATCH, validar_batch, validar_metodo
from bitrix24_mcp.config import Conta
from bitrix24_mcp.logging_setup import blindar_loggers_http, logger_da_conta
from bitrix24_mcp.sanitize import mascarar_segredos

blindar_loggers_http()

TAMANHO_PAGINA = 50
TIMEOUT_SEGUNDOS = 30.0
MAX_TENTATIVAS = 3
INTERVALO_MIN_PADRAO = 0.5  # ~2 requisições/segundo por portal
# Acima deste volume a paginação por offset em batch fica cara; usa-se ">ID" + start=-1.
LIMIAR_MODO_ID = TAMANHO_PAGINA * MAX_COMANDOS_BATCH

_ERROS_RETENTAVEIS = {"QUERY_LIMIT_EXCEEDED", "OPERATION_TIME_LIMIT"}
_ERROS_ACESSO = {
    "INVALID_CREDENTIALS",
    "NO_AUTH_FOUND",
    "ACCESS_DENIED",
    "INSUFFICIENT_SCOPE",
    "AUTHORIZATION_ERROR",
    "WRONG_AUTH_TYPE",
}


class BitrixError(Exception):
    """Erro devolvido pelo Bitrix24 ou de comunicação, com mensagem segura (sem segredos)."""

    def __init__(self, mensagem: str, codigo: str | None = None):
        super().__init__(mascarar_segredos(mensagem))
        self.codigo = codigo


@dataclass
class ResultadoLista:
    registros: list[Any]
    total: int | None  # total informado pelo Bitrix (None se indisponível)


def http_build_query(params: Mapping[str, Any]) -> str:
    """Serializa parâmetros no formato PHP (filter[>ID]=10&select[0]=ID), usado no batch."""
    pares: list[tuple[str, str]] = []

    def achatar(prefixo: str, valor: Any) -> None:
        if isinstance(valor, Mapping):
            for k, v in valor.items():
                achatar(f"{prefixo}[{k}]", v)
        elif isinstance(valor, (list, tuple)):
            for i, v in enumerate(valor):
                achatar(f"{prefixo}[{i}]", v)
        elif isinstance(valor, bool):
            pares.append((prefixo, "Y" if valor else "N"))
        elif valor is None:
            pares.append((prefixo, ""))
        else:
            pares.append((prefixo, str(valor)))

    for chave, valor in params.items():
        achatar(str(chave), valor)
    return urlencode(pares)


def _extrair(resultado: Any, chave: str | None) -> list[Any]:
    if chave is not None:
        if isinstance(resultado, Mapping):
            resultado = resultado.get(chave, [])
        else:
            resultado = []
    if isinstance(resultado, Mapping):
        return list(resultado.values())
    return list(resultado or [])


def _como_dict(valor: Any) -> dict[str, Any]:
    # O PHP serializa dicionário vazio como lista vazia.
    return dict(valor) if isinstance(valor, Mapping) else {}


class BitrixClient:
    def __init__(
        self,
        conta: Conta,
        *,
        max_registros: int,
        transport: httpx.AsyncBaseTransport | None = None,
        intervalo_min: float = INTERVALO_MIN_PADRAO,
        backoff_base: float = 1.0,
        timeout: float = TIMEOUT_SEGUNDOS,
    ):
        self.conta = conta
        self.max_registros = max_registros
        self._intervalo_min = intervalo_min
        self._backoff_base = backoff_base
        self._log = logger_da_conta(__name__, conta.alias)
        self._lock = asyncio.Lock()
        self._ultimo = 0.0
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            transport=transport,
            headers={"Accept": "application/json", "User-Agent": "bitrix24-mcp-readonly"},
        )

    @property
    def alias(self) -> str:
        return self.conta.alias

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------ baixo nível
    async def _aguardar_vez(self) -> None:
        async with self._lock:
            agora = time.monotonic()
            espera = self._ultimo + self._intervalo_min - agora
            if espera > 0:
                await asyncio.sleep(espera)
            self._ultimo = time.monotonic()

    async def _post(self, metodo: str, params: Mapping[str, Any]) -> dict[str, Any]:
        url = f"{self.conta.webhook}{metodo}.json"
        for tentativa in range(1, MAX_TENTATIVAS + 1):
            await self._aguardar_vez()
            self._log.debug("Chamando %s (tentativa %d)", metodo, tentativa)
            try:
                resp = await self._http.post(url, json=dict(params))
            except httpx.TimeoutException:
                raise BitrixError(
                    f"O Bitrix24 não respondeu em {TIMEOUT_SEGUNDOS:.0f}s ao chamar {metodo}. "
                    "Tente um filtro mais restrito ou um limite menor."
                ) from None
            except httpx.HTTPError as exc:
                raise BitrixError(
                    f"Falha de comunicação com o Bitrix24 ao chamar {metodo} ({type(exc).__name__})."
                ) from None

            try:
                corpo = resp.json()
            except ValueError:
                corpo = None

            codigo = ""
            descricao = ""
            if isinstance(corpo, Mapping) and corpo.get("error"):
                codigo = str(corpo.get("error") or "")
                descricao = str(corpo.get("error_description") or "")
            elif resp.status_code >= 400 or not isinstance(corpo, Mapping):
                codigo = "QUERY_LIMIT_EXCEEDED" if resp.status_code == 503 else f"HTTP_{resp.status_code}"
                descricao = f"Resposta HTTP {resp.status_code} inesperada."

            if not codigo:
                return dict(corpo)  # type: ignore[arg-type]

            if codigo.upper() in _ERROS_RETENTAVEIS and tentativa < MAX_TENTATIVAS:
                atraso = self._backoff_base * (2 ** (tentativa - 1))
                self._log.warning("%s em %s; nova tentativa em %.1fs", codigo, metodo, atraso)
                await asyncio.sleep(atraso)
                continue
            raise self._erro_amigavel(metodo, codigo, descricao, resp.status_code)

        raise BitrixError(f"Falha ao chamar {metodo}.")  # pragma: no cover

    def _erro_amigavel(self, metodo: str, codigo: str, descricao: str, status: int) -> BitrixError:
        cod = codigo.upper()
        if cod in _ERROS_RETENTAVEIS:
            msg = (
                f"Limite de requisições do Bitrix24 excedido ao chamar {metodo} após "
                f"{MAX_TENTATIVAS} tentativas. Aguarde alguns segundos e tente novamente."
            )
        elif cod in _ERROS_ACESSO or status in (401, 403):
            msg = (
                f"Acesso negado pelo Bitrix24 em {metodo} ({codigo}). Verifique se o webhook "
                "da conta tem os escopos necessários (crm, user, imopenlines, telephony) e se o usuário técnico tem permissão de leitura."
            )
        elif cod in {"ERROR_METHOD_NOT_FOUND", "METHOD_NOT_FOUND"}:
            msg = f"O método {metodo} não está disponível neste portal ({codigo})."
        else:
            detalhe = f": {descricao}" if descricao else ""
            msg = f"Erro do Bitrix24 em {metodo} ({codigo}){detalhe}"
        self._log.warning("Erro %s em %s", codigo, metodo)
        return BitrixError(msg, codigo=codigo)

    # ------------------------------------------------------------------ API pública
    async def call(self, metodo: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Chama um método da allowlist e devolve o corpo JSON completo."""
        nome = validar_metodo(metodo)  # antes de qualquer requisição
        params = dict(params or {})
        if nome.lower() == "batch":
            validar_batch(params.get("cmd") or {})
        return await self._post(nome, params)

    async def batch(self, comandos: Mapping[str, str]) -> dict[str, Any]:
        """Executa até 50 comandos (todos validados na allowlist). Retorna result.*"""
        validar_batch(comandos)
        corpo = await self.call("batch", {"halt": 0, "cmd": dict(comandos)})
        resultado = _como_dict(corpo.get("result"))
        erros = _como_dict(resultado.get("result_error"))
        if erros:
            chave, erro = next(iter(erros.items()))
            if isinstance(erro, Mapping):
                codigo = str(erro.get("error") or "BATCH_ERROR")
                descricao = str(erro.get("error_description") or "")
            else:
                codigo, descricao = "BATCH_ERROR", str(erro)
            metodo = str(comandos.get(chave, "batch")).split("?", 1)[0]
            raise self._erro_amigavel(metodo, codigo, descricao, 200)
        return resultado

    async def obter(self, metodo: str, params: Mapping[str, Any], chave: str | None = None) -> Any:
        corpo = await self.call(metodo, params)
        resultado = corpo.get("result")
        if chave is not None and isinstance(resultado, Mapping):
            return resultado.get(chave)
        return resultado

    async def contar(self, metodo: str, params: Mapping[str, Any]) -> int:
        """Lê apenas o ``total`` da primeira página (não baixa os registros)."""
        params = dict(params)
        params["start"] = 0
        corpo = await self.call(metodo, params)
        total = corpo.get("total")
        if total is None:
            raise BitrixError(f"O Bitrix24 não informou o total para {metodo}.")
        return int(total)

    async def listar(
        self,
        metodo: str,
        params: Mapping[str, Any] | None = None,
        *,
        limite: int | None = None,
        chave_resultado: str | None = None,
        campo_id: str | None = None,
    ) -> ResultadoLista:
        """Paginação automática até ``limite`` (teto: MAX_REGISTROS).

        - Até 2.500 registros extras: páginas seguintes buscadas em lote via ``batch``
          (até 50 páginas por requisição).
        - Volumes maiores, sem ordenação personalizada e com ``campo_id``: técnica
          recomendada pelo Bitrix — ordenar por ID, filtrar ``>ID`` e usar ``start=-1``.
        """
        validar_metodo(metodo)
        teto = min(limite or self.max_registros, self.max_registros)
        params = dict(params or {})
        params.pop("start", None)

        modo_id = bool(campo_id) and not params.get("order") and teto > LIMIAR_MODO_ID + TAMANHO_PAGINA
        if modo_id:
            params["order"] = {campo_id: "ASC"}
            select = params.get("select")
            if select and "*" not in select and campo_id not in select:
                params["select"] = [*select, campo_id]

        corpo = await self.call(metodo, {**params, "start": 0})
        registros = _extrair(corpo.get("result"), chave_resultado)
        total = corpo.get("total")
        total = int(total) if total is not None else None
        proximo = corpo.get("next")

        if len(registros) >= teto or proximo is None:
            return ResultadoLista(registros[:teto], total)

        if modo_id:
            registros = await self._continuar_por_id(metodo, params, registros, teto, chave_resultado, campo_id)
        else:
            registros = await self._continuar_por_batch(
                metodo, params, registros, teto, chave_resultado, int(proximo), total
            )
        return ResultadoLista(registros[:teto], total)

    async def _continuar_por_batch(
        self,
        metodo: str,
        params: dict[str, Any],
        registros: list[Any],
        teto: int,
        chave_resultado: str | None,
        proximo: int,
        total: int | None,
    ) -> list[Any]:
        fim = proximo + (teto - len(registros))
        if total is not None:
            fim = min(fim, total)
        offsets = list(range(proximo, fim, TAMANHO_PAGINA))
        for i in range(0, len(offsets), MAX_COMANDOS_BATCH):
            lote = offsets[i : i + MAX_COMANDOS_BATCH]
            comandos = {
                f"p{n:04d}": f"{metodo}?{http_build_query({**params, 'start': off})}"
                for n, off in enumerate(lote)
            }
            resultado = await self.batch(comandos)
            paginas = _como_dict(resultado.get("result"))
            acabou = False
            for chave in sorted(comandos):
                pagina = _extrair(paginas.get(chave), chave_resultado)
                registros.extend(pagina)
                if len(pagina) < TAMANHO_PAGINA:
                    acabou = True
                    break
            if acabou or len(registros) >= teto:
                break
        return registros

    async def _continuar_por_id(
        self,
        metodo: str,
        params: dict[str, Any],
        registros: list[Any],
        teto: int,
        chave_resultado: str | None,
        campo_id: str,
    ) -> list[Any]:
        filtro_base = dict(params.get("filter") or {})
        while len(registros) < teto and registros:
            ultimo = registros[-1].get(campo_id) if isinstance(registros[-1], Mapping) else None
            if ultimo is None:
                break
            filtro = {**filtro_base, f">{campo_id}": ultimo}
            corpo = await self.call(metodo, {**params, "filter": filtro, "start": -1})
            pagina = _extrair(corpo.get("result"), chave_resultado)
            registros.extend(pagina)
            if len(pagina) < TAMANHO_PAGINA:
                break
        return registros
