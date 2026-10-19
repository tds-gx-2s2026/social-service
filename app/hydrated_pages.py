"""Paginas keyset hidratadas contra Identity, con relleno.

Social guarda solo UUIDs (spike #64): nombre y avatar salen de Identity, que
omite las cuentas suspendidas o eliminadas. Si una tanda pierde filas por eso,
la pagina se completa con la siguiente para no devolver paginas cortas teniendo
filas visibles de sobra. Las vueltas se acotan para no encadenar llamadas a
Identity sin techo: agotarlas deja una pagina corta con cursor no nulo.
"""

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import TypeVar
from uuid import UUID

from app.cursors import encode_cursor

PAGE_SIZE = 20

Row = TypeVar("Row")
Keyset = tuple[datetime, UUID]


async def fill_hydrated_page(
    *,
    fetch_rows: Callable[[Keyset | None, int], list[Row]],
    profile_id: Callable[[Row], UUID],
    keyset: Callable[[Row], Keyset],
    fetch_profiles: Callable[[list[str]], Awaitable[dict[str, dict]]],
    after: Keyset | None,
    max_passes: int,
    page_size: int = PAGE_SIZE,
) -> tuple[list[tuple[Row, dict]], str | None]:
    """Hasta page_size pares (fila, perfil) y el cursor de la pagina siguiente.

    fetch_rows(after, limit) trae hasta limit filas posteriores a after, en el
    orden de la lista. El cursor avanza sobre lo examinado y no sobre lo
    devuelto: lo que Identity omitio no se vuelve a pedir, y la pagina
    siguiente nunca saltea ni repite una fila visible. Un cursor nulo es la
    unica senal de fin de lista.
    """
    entries: list[tuple[Row, dict]] = []
    has_more = False

    for _ in range(max_passes):
        missing = page_size - len(entries)
        # Una fila de mas, que no se hidrata, dice si queda algo detras.
        rows = fetch_rows(after, missing + 1)
        has_more = len(rows) > missing
        batch = rows[:missing]
        if not batch:
            break

        profiles = await fetch_profiles([str(profile_id(row)) for row in batch])
        entries.extend(
            (row, profiles[str(profile_id(row))])
            for row in batch
            if str(profile_id(row)) in profiles
        )
        after = keyset(batch[-1])
        if not has_more or len(entries) == page_size:
            break

    next_cursor = encode_cursor(*after) if has_more and after is not None else None
    return entries, next_cursor
