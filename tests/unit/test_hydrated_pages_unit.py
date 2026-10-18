"""fill_hydrated_page contra filas en memoria.

fetch_rows simula la query keyset: devuelve las filas estrictamente posteriores
al cursor en orden (created_at, id) descendente, hasta `limit`.
"""

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

from app.cursors import decode_cursor
from app.hydrated_pages import PAGE_SIZE, fill_hydrated_page


@dataclass(frozen=True)
class _Row:
    id: uuid.UUID
    user_id: uuid.UUID
    created_at: datetime


def _rows(n: int) -> list[_Row]:
    base = datetime(2026, 10, 1, tzinfo=UTC)
    return [
        _Row(id=uuid.uuid4(), user_id=uuid.uuid4(), created_at=base - timedelta(minutes=i))
        for i in range(n)
    ]


def _fetcher(rows: list[_Row]):
    calls: list[tuple] = []

    def fetch(after, limit):
        calls.append((after, limit))
        visible = rows if after is None else [r for r in rows if (r.created_at, r.id) < after]
        return visible[:limit]

    return fetch, calls


def _profiles(omit: set[uuid.UUID] = frozenset()):
    async def fake(ids):
        return {i: {"id": i, "username": f"@{i[:6]}"} for i in ids if uuid.UUID(i) not in omit}

    return AsyncMock(side_effect=fake)


def _run(rows, fetch_profiles, after=None, max_passes=5):
    fetch, calls = _fetcher(rows)
    entries, cursor = asyncio.run(
        fill_hydrated_page(
            fetch_rows=fetch,
            profile_id=lambda row: row.user_id,
            keyset=lambda row: (row.created_at, row.id),
            fetch_profiles=fetch_profiles,
            after=after,
            max_passes=max_passes,
        )
    )
    return entries, cursor, calls


def test_pagina_llena_con_filas_detras_deja_cursor_en_la_ultima_examinada():
    rows = _rows(PAGE_SIZE + 5)
    profiles = _profiles()

    entries, cursor, calls = _run(rows, profiles)

    assert [row for row, _ in entries] == rows[:PAGE_SIZE]
    assert decode_cursor(cursor) == (rows[PAGE_SIZE - 1].created_at, rows[PAGE_SIZE - 1].id)
    # Pide una fila de mas solo para saber si hay algo detras; esa no se hidrata.
    assert calls == [(None, PAGE_SIZE + 1)]
    profiles.assert_awaited_once_with([str(r.user_id) for r in rows[:PAGE_SIZE]])


def test_rellena_con_otra_vuelta_cuando_identity_omite_perfiles():
    rows = _rows(PAGE_SIZE + 2)
    omitted = {rows[0].user_id, rows[5].user_id}

    entries, cursor, calls = _run(rows, _profiles(omitted))

    assert len(entries) == PAGE_SIZE
    assert all(row.user_id not in omitted for row, _ in entries)
    assert cursor is None
    # La segunda vuelta pide solo lo que falta (2) mas una de control.
    assert calls[1] == ((rows[PAGE_SIZE - 1].created_at, rows[PAGE_SIZE - 1].id), 3)


def test_agotar_las_vueltas_devuelve_pagina_corta_con_cursor():
    rows = _rows(100)
    profiles = _profiles({r.user_id for r in rows})

    entries, cursor, _ = _run(rows, profiles, max_passes=2)

    assert entries == []
    assert cursor is not None
    assert profiles.await_count == 2


def test_lista_vacia_no_llama_a_identity():
    profiles = _profiles()

    entries, cursor, _ = _run([], profiles)

    assert entries == []
    assert cursor is None
    profiles.assert_not_awaited()


def test_arranca_despues_del_cursor_recibido():
    rows = _rows(10)
    after = (rows[3].created_at, rows[3].id)

    entries, cursor, _ = _run(rows, _profiles(), after=after)

    assert [row for row, _ in entries] == rows[4:]
    assert cursor is None
