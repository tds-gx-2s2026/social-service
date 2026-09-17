"""
Unit tests para GET /profiles/{id}/followers y /following.

Mismo estilo "London" que test_follows_unit.py: se reemplaza la sesion de DB
por un MagicMock configurado con side_effect por cada db.query() distinto
(hay 5 posibles en el camino feliz: bloqueo con el dueño, pagina de follows,
bloqueados por el viewer, bloqueados del viewer, follows del viewer hacia la
pagina), y get_profiles_batch se mockea para no llamar a Identity de verdad.
"""

import asyncio
import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.auth import AuthenticatedContext
from app.models import Block, Follow, FollowStatus
from app.routers.profiles import _decode_cursor, _encode_cursor, list_followers, list_following


def _context(user_id: uuid.UUID) -> AuthenticatedContext:
    return AuthenticatedContext(sub=str(user_id), role="USER", sid="session")


def _mock_db(
    *,
    block_between=None,
    follow_rows=None,
    blocked_by_viewer=None,
    blocked_of_viewer=None,
    viewer_pairs=None,
):
    block_query = MagicMock()
    block_query.filter.return_value.first.return_value = block_between

    follows_query = MagicMock()
    follows_query.filter.return_value.order_by.return_value.limit.return_value.all.return_value = (
        follow_rows or []
    )

    blocked_by_viewer_query = MagicMock()
    blocked_by_viewer_query.filter.return_value = blocked_by_viewer or []

    blocked_of_viewer_query = MagicMock()
    blocked_of_viewer_query.filter.return_value = blocked_of_viewer or []

    viewer_status_query = MagicMock()
    viewer_status_query.filter.return_value = viewer_pairs or []

    db = MagicMock()
    db.query.side_effect = [
        block_query,
        follows_query,
        blocked_by_viewer_query,
        blocked_of_viewer_query,
        viewer_status_query,
    ]
    return db


def _accepted_follow(follower_id, followee_id, accepted_at=None):
    return Follow(
        id=uuid.uuid4(),
        follower_id=follower_id,
        followee_id=followee_id,
        status=FollowStatus.ACCEPTED,
        accepted_at=accepted_at or datetime.now(UTC),
    )


def test_seguidores_bloqueo_con_el_dueño_devuelve_404():
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    db = _mock_db(block_between=Block(blocker_id=target, blocked_id=viewer))

    with pytest.raises(HTTPException) as error:
        asyncio.run(list_followers(target, None, _context(viewer), db))

    assert error.value.status_code == 404


def test_seguidores_expone_perfil_y_estado_del_viewer():
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    other = uuid.uuid4()
    db = _mock_db(
        follow_rows=[_accepted_follow(other, target)],
        viewer_pairs=[(other, FollowStatus.ACCEPTED)],
    )
    profiles = AsyncMock(
        return_value={str(other): {"username": "@o", "displayName": "O", "avatarUrl": None}}
    )

    with patch("app.routers.profiles.get_profiles_batch", profiles):
        result = asyncio.run(list_followers(target, None, _context(viewer), db))

    assert len(result.items) == 1
    assert result.items[0].id == other
    assert result.items[0].username == "@o"
    assert result.items[0].viewerFollowStatus == "ACCEPTED"
    assert result.nextCursor is None
    profiles.assert_awaited_once_with([str(other)])


def test_seguidores_sin_relacion_previa_marca_none():
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    other = uuid.uuid4()
    db = _mock_db(follow_rows=[_accepted_follow(other, target)])
    profiles = AsyncMock(
        return_value={str(other): {"username": "@o", "displayName": "O", "avatarUrl": None}}
    )

    with patch("app.routers.profiles.get_profiles_batch", profiles):
        result = asyncio.run(list_followers(target, None, _context(viewer), db))

    assert result.items[0].viewerFollowStatus == "NONE"


def test_seguidores_marca_self_cuando_el_viewer_esta_en_la_lista():
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    db = _mock_db(follow_rows=[_accepted_follow(viewer, target)])
    profiles = AsyncMock(
        return_value={str(viewer): {"username": "@v", "displayName": "V", "avatarUrl": None}}
    )

    with patch("app.routers.profiles.get_profiles_batch", profiles):
        result = asyncio.run(list_followers(target, None, _context(viewer), db))

    assert result.items[0].viewerFollowStatus == "SELF"


def test_seguidores_excluye_usuarios_bloqueados_sin_llamar_a_identity():
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    blocked_user = uuid.uuid4()
    db = _mock_db(
        follow_rows=[_accepted_follow(blocked_user, target)],
        blocked_by_viewer=[(blocked_user,)],
    )
    profiles = AsyncMock(return_value={})

    with patch("app.routers.profiles.get_profiles_batch", profiles):
        result = asyncio.run(list_followers(target, None, _context(viewer), db))

    assert result.items == []
    profiles.assert_not_awaited()


def test_seguidores_omite_usuarios_sin_perfil_activo():
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    other = uuid.uuid4()
    db = _mock_db(follow_rows=[_accepted_follow(other, target)])
    profiles = AsyncMock(return_value={})

    with patch("app.routers.profiles.get_profiles_batch", profiles):
        result = asyncio.run(list_followers(target, None, _context(viewer), db))

    assert result.items == []


def test_seguidores_arma_nextcursor_cuando_hay_mas_de_20():
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    rows = [_accepted_follow(uuid.uuid4(), target) for _ in range(21)]
    db = _mock_db(follow_rows=rows)
    profiles = AsyncMock(
        return_value={
            str(row.follower_id): {"username": "@u", "displayName": "U", "avatarUrl": None}
            for row in rows
        }
    )

    with patch("app.routers.profiles.get_profiles_batch", profiles):
        result = asyncio.run(list_followers(target, None, _context(viewer), db))

    assert len(result.items) == 20
    assert result.nextCursor is not None


def test_siguiendo_usa_al_seguido_como_otro_extremo():
    viewer = uuid.uuid4()
    followed = uuid.uuid4()
    db = _mock_db(
        follow_rows=[_accepted_follow(viewer, followed)],
        viewer_pairs=[(followed, FollowStatus.ACCEPTED)],
    )
    profiles = AsyncMock(
        return_value={str(followed): {"username": "@f", "displayName": "F", "avatarUrl": None}}
    )

    with patch("app.routers.profiles.get_profiles_batch", profiles):
        result = asyncio.run(list_following(viewer, None, _context(viewer), db))

    assert result.items[0].id == followed
    assert result.items[0].viewerFollowStatus == "ACCEPTED"


def test_cursor_invalido_lanza_400():
    with pytest.raises(HTTPException) as error:
        _decode_cursor("abc")

    assert error.value.status_code == 400


def test_cursor_ida_y_vuelta():
    now = datetime.now(UTC)
    item_id = uuid.uuid4()

    cursor = _encode_cursor(now, item_id)
    decoded_time, decoded_id = _decode_cursor(cursor)

    assert decoded_id == item_id
    assert decoded_time == now


def test_cursor_none_no_filtra():
    assert _decode_cursor(None) is None
