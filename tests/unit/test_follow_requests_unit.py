"""Unit tests de /follow-requests.

Mismo aislamiento que test_blocks_unit.py: sesion -> MagicMock, Identity y los
helpers transaccionales -> patch, handlers llamados directo con asyncio.run.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.auth import AuthenticatedContext
from app.follow_counts import FollowCounts
from app.hydrated_pages import PAGE_SIZE
from app.models import Follow, FollowStatus, NotificationOutbox
from app.routers.follow_requests import (
    NOT_FOUND,
    approve_follow_request,
    list_follow_requests,
    reject_follow_request,
)


def _context(user_id: uuid.UUID) -> AuthenticatedContext:
    return AuthenticatedContext(sub=str(user_id), role="USER", sid="session")


def _profile(user_id: uuid.UUID) -> dict:
    return {
        "id": str(user_id),
        "username": f"@u{str(user_id)[:8]}",
        "displayName": "Nombre",
        "avatarUrl": None,
    }


def _pending(followee: uuid.UUID, n: int) -> list[Follow]:
    base = datetime(2026, 10, 1, tzinfo=UTC)
    return [
        Follow(
            id=uuid.uuid4(),
            follower_id=uuid.uuid4(),
            followee_id=followee,
            status=FollowStatus.PENDING,
            created_at=base - timedelta(minutes=i),
        )
        for i in range(n)
    ]


def _stub_first_round(db: MagicMock, rows: list[Follow]) -> None:
    # Primera vuelta sin cursor: db.query(Follow).filter(...).order_by(...).limit(...)
    chain = db.query.return_value.filter.return_value
    chain.order_by.return_value.limit.return_value.all.return_value = rows


# --- list_follow_requests ---------------------------------------------------


def test_lista_hidrata_al_solicitante_con_su_fecha():
    viewer = uuid.uuid4()
    rows = _pending(viewer, 2)
    db = MagicMock()
    _stub_first_round(db, rows)
    profiles = AsyncMock(return_value={str(r.follower_id): _profile(r.follower_id) for r in rows})

    with patch("app.routers.follow_requests.get_profiles_batch", new=profiles):
        result = asyncio.run(list_follow_requests(None, _context(viewer), db))

    assert [item.id for item in result.items] == [r.follower_id for r in rows]
    assert result.items[0].requestedAt == rows[0].created_at
    assert result.items[0].username.startswith("@u")
    assert result.nextCursor is None
    profiles.assert_awaited_once_with([str(r.follower_id) for r in rows])


def test_lista_descarta_a_quien_identity_omite():
    viewer = uuid.uuid4()
    rows = _pending(viewer, 3)
    db = MagicMock()
    _stub_first_round(db, rows)
    visible = {str(r.follower_id): _profile(r.follower_id) for r in rows[1:]}

    with patch(
        "app.routers.follow_requests.get_profiles_batch", new=AsyncMock(return_value=visible)
    ):
        result = asyncio.run(list_follow_requests(None, _context(viewer), db))

    assert [item.id for item in result.items] == [r.follower_id for r in rows[1:]]


def test_lista_llena_anuncia_cursor():
    viewer = uuid.uuid4()
    rows = _pending(viewer, PAGE_SIZE + 1)
    db = MagicMock()
    _stub_first_round(db, rows)
    profiles = {str(r.follower_id): _profile(r.follower_id) for r in rows}

    with patch(
        "app.routers.follow_requests.get_profiles_batch", new=AsyncMock(return_value=profiles)
    ):
        result = asyncio.run(list_follow_requests(None, _context(viewer), db))

    assert len(result.items) == PAGE_SIZE
    assert result.nextCursor is not None


def test_lista_cursor_invalido_devuelve_400():
    with pytest.raises(HTTPException) as caught:
        asyncio.run(list_follow_requests("no-es-un-cursor", _context(uuid.uuid4()), MagicMock()))

    assert caught.value.status_code == 400


def test_lista_propaga_el_503_de_identity():
    viewer = uuid.uuid4()
    db = MagicMock()
    _stub_first_round(db, _pending(viewer, 1))
    down = AsyncMock(
        side_effect=HTTPException(status_code=503, detail="Identity service unavailable")
    )

    with (
        patch("app.routers.follow_requests.get_profiles_batch", new=down),
        pytest.raises(HTTPException) as caught,
    ):
        asyncio.run(list_follow_requests(None, _context(viewer), db))

    assert caught.value.status_code == 503


# --- approve / reject ---------------------------------------------------------


def _transactional(blocked: bool = False):
    """Parchea los helpers que tocan Postgres de verdad (advisory lock y bloqueo)."""
    lock = MagicMock()
    return lock, (
        patch("app.routers.follow_requests.lock_user_pair", new=lock),
        patch("app.routers.follow_requests.pair_is_blocked", return_value=blocked),
        patch(
            "app.routers.follow_requests.follow_counts",
            return_value=FollowCounts(followers=7, following=0),
        ),
    )


def _approve(db, requester, viewer, blocked=False):
    lock, patches = _transactional(blocked)
    with patches[0], patches[1], patches[2]:
        result = asyncio.run(approve_follow_request(requester, _context(viewer), db))
    return result, lock


def test_aprobar_pendiente_la_acepta_y_devuelve_seguidores():
    requester, viewer = uuid.uuid4(), uuid.uuid4()
    db = MagicMock()
    db.execute.return_value.rowcount = 1

    result, lock = _approve(db, requester, viewer)

    assert result.status == "ACCEPTED"
    assert result.followersCount == 7
    lock.assert_called_once_with(db, requester, viewer)
    db.commit.assert_called_once()


def test_aprobar_deja_el_evento_de_nuevo_seguidor_en_el_outbox():
    # H1 (udesa-x#45): quien aprueba gana un seguidor, el solicitante.
    requester, viewer = uuid.uuid4(), uuid.uuid4()
    db = MagicMock()
    db.execute.return_value.rowcount = 1

    _approve(db, requester, viewer)

    events = [
        call.args[0]
        for call in db.add.call_args_list
        if isinstance(call.args[0], NotificationOutbox)
    ]
    assert len(events) == 1
    assert events[0].actor_id == requester
    assert events[0].recipient_id == viewer


def test_reaprobar_una_solicitud_ya_aceptada_no_repite_el_evento():
    db = MagicMock()
    db.execute.return_value.rowcount = 0
    db.query.return_value.filter.return_value.first.return_value = (uuid.uuid4(),)

    _approve(db, uuid.uuid4(), uuid.uuid4())

    assert not any(isinstance(call.args[0], NotificationOutbox) for call in db.add.call_args_list)


def test_aprobar_dos_veces_es_idempotente():
    requester, viewer = uuid.uuid4(), uuid.uuid4()
    db = MagicMock()
    db.execute.return_value.rowcount = 0
    # Ya no queda PENDING, pero la relacion existe ACCEPTED: es un reintento.
    db.query.return_value.filter.return_value.first.return_value = (uuid.uuid4(),)

    result, _ = _approve(db, requester, viewer)

    assert result.status == "ACCEPTED"


def test_aprobar_sin_solicitud_devuelve_404():
    db = MagicMock()
    db.execute.return_value.rowcount = 0
    db.query.return_value.filter.return_value.first.return_value = None

    with pytest.raises(HTTPException) as caught:
        _approve(db, uuid.uuid4(), uuid.uuid4())

    assert caught.value.status_code == 404
    assert caught.value.detail == NOT_FOUND
    db.commit.assert_not_called()


def test_aprobar_con_bloqueo_devuelve_el_mismo_404_sin_tocar_la_fila():
    db = MagicMock()

    with pytest.raises(HTTPException) as caught:
        _approve(db, uuid.uuid4(), uuid.uuid4(), blocked=True)

    assert caught.value.status_code == 404
    assert caught.value.detail == NOT_FOUND
    db.execute.assert_not_called()
    db.commit.assert_not_called()


def _reject(db, requester, viewer):
    lock, patches = _transactional()
    with patches[0], patches[1], patches[2]:
        result = asyncio.run(reject_follow_request(requester, _context(viewer), db))
    return result, lock


def test_rechazar_pendiente_la_borra():
    requester, viewer = uuid.uuid4(), uuid.uuid4()
    db = MagicMock()
    db.execute.return_value.rowcount = 1

    result, lock = _reject(db, requester, viewer)

    assert result.rejected is True
    lock.assert_called_once_with(db, requester, viewer)
    db.commit.assert_called_once()


def test_rechazar_sin_pendiente_devuelve_404():
    # Cubre tambien el follow ya ACCEPTED: el DELETE filtra por PENDING y no lo toca.
    db = MagicMock()
    db.execute.return_value.rowcount = 0

    with pytest.raises(HTTPException) as caught:
        _reject(db, uuid.uuid4(), uuid.uuid4())

    assert caught.value.status_code == 404
    assert caught.value.detail == NOT_FOUND
    db.commit.assert_not_called()
