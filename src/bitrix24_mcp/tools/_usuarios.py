"""Tradução de IDs de usuário (responsáveis) em nomes, para anexar às respostas de CRM."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from bitrix24_mcp.client import BitrixClient, http_build_query

METODO_USER_GET = "user.get"
MAX_COMANDOS_BATCH = 50
# Campo de ID de usuário -> campo de nome acrescentado ao registro.
CAMPOS_USUARIO = {"ASSIGNED_BY_ID": "ASSIGNED_BY_NOME"}


def nome_completo(u: Mapping[str, Any]) -> str | None:
    partes = [str(u.get(c) or "").strip() for c in ("NAME", "LAST_NAME")]
    nome = " ".join(p for p in partes if p)
    return nome or None


async def nomes_usuarios(cli: BitrixClient, ids: Iterable[Any]) -> dict[str, str | None]:
    """Busca os nomes dos usuários (ativos ou não) em lotes de até 50 comandos ``user.get``."""
    unicos = sorted({str(i) for i in ids if str(i or "").strip().isdigit() and int(i) > 0}, key=int)
    saida: dict[str, str | None] = {}
    for i in range(0, len(unicos), MAX_COMANDOS_BATCH):
        lote = unicos[i : i + MAX_COMANDOS_BATCH]
        comandos = {f"u{uid}": f"{METODO_USER_GET}?{http_build_query({'filter': {'ID': uid}})}" for uid in lote}
        resultado = await cli.batch(comandos)
        paginas = resultado.get("result") or {}
        for uid in lote:
            itens = paginas.get(f"u{uid}") if isinstance(paginas, Mapping) else None
            usuario = next((x for x in (itens or []) if isinstance(x, Mapping)), None)
            saida[uid] = nome_completo(usuario) if usuario else None
    return saida


async def anexar_nomes_responsaveis(cli: BitrixClient, registros: list[Any]) -> None:
    """Acrescenta ``ASSIGNED_BY_NOME`` aos registros que trazem ``ASSIGNED_BY_ID``."""
    dicts = [r for r in registros if isinstance(r, dict)]
    ids = [r[c] for r in dicts for c in CAMPOS_USUARIO if r.get(c)]
    if not ids:
        return
    nomes = await nomes_usuarios(cli, ids)
    for r in dicts:
        for campo_id, campo_nome in CAMPOS_USUARIO.items():
            if campo_id in r:
                r[campo_nome] = nomes.get(str(r[campo_id])) if r[campo_id] else None
