"""
Unit tests para POST/DELETE /blocks y GET /blocks.

Mismo aislamiento "London" que test_follows_unit.py y test_profile_social_unit.py:
sesion de DB -> MagicMock, llamadas a Identity -> unittest.mock.patch. Los
handlers se llaman directo (asyncio.run) en vez de via TestClient, siguiendo
el estilo de test_profile_social_unit.py.

Las paginas de GET /blocks ya estan cubiertas contra Postgres real en
tests/integration/test_blocks_list.py; estos tests pinean la misma logica del
loop de relleno contra una sesion mockeada.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from app.auth import AuthenticatedContext
from app.models import Block
from app.routers.blocks import PAGE_SIZE, create_block, delete_block, list_blocks
from app.schemas import BlockListResponse


def _context(user_id: uuid.UUID) -> AuthenticatedContext:
    return AuthenticatedContext(sub=str(user_id), role="USER", sid="session")


def _profile(user_id: uuid.UUID) -> dict:
    return {
        "id": str(user_id),
        "username": f"@u{str(user_id)[:8]}",
        "displayName": "Nombre",
        "avatarUrl": None,
    }


def _stub_first_round(db: MagicMock, rows: list[Block]) -> None:
    # La primera vuelta de _page_query no lleva cursor, asi que solo hace un
    # .filter(): db.query(Block).filter(blocker_id == ...).order_by(...).limit(...)
    chain = db.query.return_value.filter.return_value
    chain.order_by.return_value.limit.return_value.all.return_value = rows


def _rows(blocker: uuid.UUID, n: int) -> list[Block]:
    base = datetime(2026, 1, 1, tzinfo=UTC)
    return [
        Block(
            id=uuid.uuid4(),
            blocker_id=blocker,
            blocked_id=uuid.uuid4(),
            created_at=base - timedelta(minutes=i),
        )
        for i in range(n)
    ]


# --- create_block ---------------------------------------------------------


def test_bloquearse_a_si_mismo_devuelve_400():
    user_id = uuid.uuid4()
    db = MagicMock()

    with pytest.raises(HTTPException) as caught:
        asyncio.run(create_block(user_id, _context(user_id), db))

    assert caught.value.status_code == 400
    assert caught.value.detail == "Cannot block yourself"
    db.query.assert_not_called()


def test_bloqueo_existente_es_idempotente_y_no_llama_a_identity():
    # Arrange: ya existe el bloqueo, asi que no hace falta validar que el
    # target exista en Identity (CA.3 solo necesita romper el follow vivo).
    blocker, target = uuid.uuid4(), uuid.uuid4()
    existing = Block(id=uuid.uuid4(), blocker_id=blocker, blocked_id=target)
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = existing
    identity = AsyncMock()

    with patch("app.routers.blocks.assert_user_exists", new=identity):
        result = asyncio.run(create_block(target, _context(blocker), db))

    assert result is existing
    identity.assert_not_awaited()
    db.add.assert_not_called()
    db.commit.assert_called_once()
    # CA.3: aunque el bloqueo ya existiera, el follow que sobrevivio a una
    # carrera se borra igual.
    # un DELETE de follows y dos limpiezas de listas (una por sentido)
    assert db.query.return_value.filter.return_value.delete.call_count == 3


def test_crea_bloqueo_nuevo_llama_a_identity_y_borra_el_follow():
    blocker, target = uuid.uuid4(), uuid.uuid4()
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None

    def _simulate_refresh(obj):
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        if getattr(obj, "created_at", None) is None:
            obj.created_at = datetime.now(UTC)

    db.refresh.side_effect = _simulate_refresh
    identity = AsyncMock()

    with patch("app.routers.blocks.assert_user_exists", new=identity):
        result = asyncio.run(create_block(target, _context(blocker), db))

    identity.assert_awaited_once_with(str(target))
    assert result.blocker_id == blocker
    assert result.blocked_id == target
    added = [call.args[0] for call in db.add.call_args_list]
    assert len(added) == 1
    assert isinstance(added[0], Block)
    # un DELETE de follows y dos limpiezas de listas (una por sentido)
    assert db.query.return_value.filter.return_value.delete.call_count == 3
    db.commit.assert_called_once()


def test_bloqueo_concurrente_devuelve_el_que_gano_la_carrera():
    # side_effect: chequeo de bloqueo existente (None) y, tras el IntegrityError,
    # el lookup que revela al ganador de la carrera contra la unicidad del par.
    blocker, target = uuid.uuid4(), uuid.uuid4()
    winner = Block(id=uuid.uuid4(), blocker_id=blocker, blocked_id=target)
    db = MagicMock()
    db.query.return_value.filter.return_value.first.side_effect = [None, winner]
    db.commit.side_effect = IntegrityError("duplicate", {}, Exception("unique"))
    identity = AsyncMock()

    with patch("app.routers.blocks.assert_user_exists", new=identity):
        result = asyncio.run(create_block(target, _context(blocker), db))

    assert result is winner
    db.rollback.assert_called_once()


def test_bloqueo_integrity_error_no_relacionado_se_propaga():
    # El segundo lookup no encuentra un bloqueo concurrente: el IntegrityError
    # no era la carrera esperada y no se puede tragar como si lo fuera.
    blocker, target = uuid.uuid4(), uuid.uuid4()
    db = MagicMock()
    db.query.return_value.filter.return_value.first.side_effect = [None, None]
    failure = IntegrityError("foreign key", {}, Exception("unexpected"))
    db.commit.side_effect = failure
    identity = AsyncMock()

    with (
        patch("app.routers.blocks.assert_user_exists", new=identity),
        pytest.raises(IntegrityError) as caught,
    ):
        asyncio.run(create_block(target, _context(blocker), db))

    assert caught.value is failure
    db.rollback.assert_called_once()


# --- delete_block -----------------------------------------------------------


def test_desbloqueo_exitoso_borra_y_confirma():
    blocker, target = uuid.uuid4(), uuid.uuid4()
    existing = Block(id=uuid.uuid4(), blocker_id=blocker, blocked_id=target)
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = existing

    result = asyncio.run(delete_block(target, _context(blocker), db))

    assert result.blocked is False
    db.delete.assert_called_once_with(existing)
    db.commit.assert_called_once()


def test_desbloqueo_404_si_no_existe():
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None

    with pytest.raises(HTTPException) as caught:
        asyncio.run(delete_block(uuid.uuid4(), _context(uuid.uuid4()), db))

    assert caught.value.status_code == 404
    assert caught.value.detail == "Block not found"
    db.delete.assert_not_called()


# --- list_blocks --------------------------------------------------------------


def test_pagina_llena_sin_relleno_deja_cursor_para_seguir():
    # 21 filas (PAGE_SIZE + 1): la pagina se completa con la primera tanda y
    # queda una fila detras, asi que hay que anunciar nextCursor.
    viewer = uuid.uuid4()
    rows = _rows(viewer, PAGE_SIZE + 1)
    profiles = {str(row.blocked_id): _profile(row.blocked_id) for row in rows}
    db = MagicMock()
    _stub_first_round(db, rows)
    get_profiles = AsyncMock(return_value=profiles)

    with patch("app.routers.blocks.get_profiles_batch", new=get_profiles):
        result = asyncio.run(list_blocks(None, _context(viewer), db))

    assert isinstance(result, BlockListResponse)
    assert len(result.items) == PAGE_SIZE
    assert result.nextCursor is not None
    get_profiles.assert_awaited_once()
    queried_ids = get_profiles.call_args.args[0]
    # La fila 21 (la que solo confirma que hay mas) nunca se manda a Identity.
    assert queried_ids == [str(row.blocked_id) for row in rows[:PAGE_SIZE]]


def test_relleno_top_up_cuando_identity_omite_perfiles():
    # Regresion del mismo caso que tests/integration/test_blocks_list.py
    # (P2 de PR #14), pero contra una sesion mockeada y en una sola llamada
    # al handler: la primera tanda pierde 2 items por omision de Identity y
    # el loop pide una segunda tanda para completar los 20.
    viewer = uuid.uuid4()
    round1 = _rows(viewer, PAGE_SIZE + 1)
    omitted = {round1[0].blocked_id, round1[5].blocked_id}
    round2 = _rows(viewer, 2)

    profiles_round1 = {
        str(row.blocked_id): _profile(row.blocked_id)
        for row in round1
        if row.blocked_id not in omitted
    }
    profiles_round2 = {str(row.blocked_id): _profile(row.blocked_id) for row in round2}
    get_profiles = AsyncMock(side_effect=[profiles_round1, profiles_round2])

    db = MagicMock()
    _stub_first_round(db, round1)
    # La segunda vuelta ya lleva cursor: _page_query hace un .filter() extra
    # sobre el resultado del primero, asi que cuelga un nivel mas abajo.
    second_round_query = db.query.return_value.filter.return_value.filter.return_value
    second_round_query.order_by.return_value.limit.return_value.all.return_value = round2

    with patch("app.routers.blocks.get_profiles_batch", new=get_profiles):
        result = asyncio.run(list_blocks(None, _context(viewer), db))

    assert len(result.items) == PAGE_SIZE
    assert result.nextCursor is None
    assert get_profiles.await_count == 2
    returned_ids = {str(item.id) for item in result.items}
    assert returned_ids.isdisjoint({str(uid) for uid in omitted})
    # segunda tanda pedida via cursor: solo las 2 filas que faltaban
    second_call_ids = get_profiles.call_args_list[1].args[0]
    assert second_call_ids == [str(row.blocked_id) for row in round2]


def test_pagina_agotada_sin_filas_devuelve_lista_vacia():
    viewer = uuid.uuid4()
    db = MagicMock()
    _stub_first_round(db, [])
    get_profiles = AsyncMock()

    with patch("app.routers.blocks.get_profiles_batch", new=get_profiles):
        result = asyncio.run(list_blocks(None, _context(viewer), db))

    assert result.items == []
    assert result.nextCursor is None
    get_profiles.assert_not_awaited()


def test_pagina_agotada_con_menos_de_page_size_no_deja_cursor():
    # Menos de PAGE_SIZE filas y sin mas atras (has_more False): se agota sin
    # llegar nunca a llenar la pagina, rama distinta de la de arriba.
    viewer = uuid.uuid4()
    rows = _rows(viewer, 5)
    profiles = {str(row.blocked_id): _profile(row.blocked_id) for row in rows}
    db = MagicMock()
    _stub_first_round(db, rows)
    get_profiles = AsyncMock(return_value=profiles)

    with patch("app.routers.blocks.get_profiles_batch", new=get_profiles):
        result = asyncio.run(list_blocks(None, _context(viewer), db))

    assert len(result.items) == 5
    assert result.nextCursor is None
    get_profiles.assert_awaited_once()


def test_cursor_invalido_devuelve_400():
    with pytest.raises(HTTPException) as caught:
        asyncio.run(list_blocks("no-es-base64-valido", _context(uuid.uuid4()), MagicMock()))

    assert caught.value.status_code == 400
