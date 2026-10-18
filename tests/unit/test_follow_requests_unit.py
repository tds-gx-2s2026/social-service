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
from app.hydrated_pages import PAGE_SIZE
from app.models import Follow, FollowStatus
from app.routers.follow_requests import list_follow_requests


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
