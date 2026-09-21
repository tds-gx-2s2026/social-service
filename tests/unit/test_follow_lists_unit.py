"""
Unit tests para GET /profiles/{id}/followers y /following.

Mismo estilo "London" que test_follows_unit.py: se reemplaza la sesion de DB
por un MagicMock que despacha cada db.query() segun la entidad pedida (bloqueo
con el dueño, tandas de follows, follows del viewer hacia la pagina), y
get_profiles_batch se mockea para no llamar a Identity de verdad. El filtro de
bloqueos vive en el SQL de la tanda: lo cubren los tests de integracion.
"""

import asyncio
import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, call, patch

import httpx
import pytest
from fastapi import HTTPException

from app import auth
from app.auth import AuthenticatedContext
from app.models import Block, Follow, FollowStatus
from app.routers.profiles import (
    MAX_PAGE_PASSES,
    _decode_cursor,
    _encode_cursor,
    list_followers,
    list_following,
)


def _context(user_id: uuid.UUID) -> AuthenticatedContext:
    return AuthenticatedContext(sub=str(user_id), role="USER", sid="session")


def _mock_db(*, block_between=None, follow_pages=(), viewer_pairs=None):
    """follow_pages: filas que devuelve cada tanda de follows, en orden de consulta."""
    block_query = MagicMock()
    block_query.filter.return_value.first.return_value = block_between

    follows_query = MagicMock()
    follows_query.filter.return_value.order_by.return_value.limit.return_value.all.side_effect = [
        list(page) for page in follow_pages
    ]

    viewer_status_query = MagicMock()
    viewer_status_query.filter.return_value = viewer_pairs or []

    def query(*entities):
        if entities[0] is Block:
            return block_query
        if entities[0] is Follow:
            return follows_query
        return viewer_status_query

    db = MagicMock()
    db.query.side_effect = query
    db.follow_limits = follows_query.filter.return_value.order_by.return_value.limit
    return db


def _profiles_except(omitidos):
    """Identity responde todos los ids pedidos salvo los que omite (suspendidos o borrados)."""

    async def profiles(ids):
        return {
            item_id: {"username": "@u", "displayName": "U", "avatarUrl": None}
            for item_id in ids
            if item_id not in omitidos
        }

    return profiles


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
        follow_pages=[[_accepted_follow(other, target)]],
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
    db = _mock_db(follow_pages=[[_accepted_follow(other, target)]])
    profiles = AsyncMock(
        return_value={str(other): {"username": "@o", "displayName": "O", "avatarUrl": None}}
    )

    with patch("app.routers.profiles.get_profiles_batch", profiles):
        result = asyncio.run(list_followers(target, None, _context(viewer), db))

    assert result.items[0].viewerFollowStatus == "NONE"


def test_seguidores_marca_self_cuando_el_viewer_esta_en_la_lista():
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    db = _mock_db(follow_pages=[[_accepted_follow(viewer, target)]])
    profiles = AsyncMock(
        return_value={str(viewer): {"username": "@v", "displayName": "V", "avatarUrl": None}}
    )

    with patch("app.routers.profiles.get_profiles_batch", profiles):
        result = asyncio.run(list_followers(target, None, _context(viewer), db))

    assert result.items[0].viewerFollowStatus == "SELF"


def test_seguidores_sin_filas_no_llama_a_identity():
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    db = _mock_db(follow_pages=[[]])
    profiles = AsyncMock(return_value={})

    with patch("app.routers.profiles.get_profiles_batch", profiles):
        result = asyncio.run(list_followers(target, None, _context(viewer), db))

    assert result.items == []
    assert result.nextCursor is None
    profiles.assert_not_awaited()


def test_seguidores_omite_usuarios_sin_perfil_activo():
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    other = uuid.uuid4()
    db = _mock_db(follow_pages=[[_accepted_follow(other, target)]])
    profiles = AsyncMock(return_value={})

    with patch("app.routers.profiles.get_profiles_batch", profiles):
        result = asyncio.run(list_followers(target, None, _context(viewer), db))

    assert result.items == []


def test_seguidores_arma_nextcursor_cuando_hay_mas_de_20():
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    rows = [_accepted_follow(uuid.uuid4(), target) for _ in range(21)]
    db = _mock_db(follow_pages=[rows])
    profiles = AsyncMock(
        return_value={
            str(row.follower_id): {"username": "@u", "displayName": "U", "avatarUrl": None}
            for row in rows
        }
    )

    with patch("app.routers.profiles.get_profiles_batch", profiles):
        result = asyncio.run(list_followers(target, None, _context(viewer), db))

    assert len(result.items) == 20
    assert result.nextCursor == _encode_cursor(rows[19].accepted_at, rows[19].id)


def test_seguidores_completa_la_pagina_con_otra_tanda_si_identity_omite_perfiles():
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    rows = [_accepted_follow(uuid.uuid4(), target) for _ in range(23)]
    sin_perfil = {str(rows[0].follower_id), str(rows[1].follower_id)}
    db = _mock_db(follow_pages=[rows[:21], rows[20:23]])
    profiles = AsyncMock(side_effect=_profiles_except(sin_perfil))

    with patch("app.routers.profiles.get_profiles_batch", profiles):
        result = asyncio.run(list_followers(target, None, _context(viewer), db))

    assert [item.id for item in result.items] == [row.follower_id for row in rows[2:22]]
    assert result.nextCursor == _encode_cursor(rows[21].accepted_at, rows[21].id)
    assert db.follow_limits.call_args_list == [call(21), call(3)]
    assert profiles.await_args_list[1] == call(
        [str(rows[20].follower_id), str(rows[21].follower_id)]
    )


def test_seguidores_deja_de_completar_despues_del_maximo_de_tandas():
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    pages = [[_accepted_follow(uuid.uuid4(), target) for _ in range(21)] for _ in range(4)]
    db = _mock_db(follow_pages=pages)
    profiles = AsyncMock(return_value={})

    with patch("app.routers.profiles.get_profiles_batch", profiles):
        result = asyncio.run(list_followers(target, None, _context(viewer), db))

    ultima_examinada = pages[MAX_PAGE_PASSES - 1][19]
    assert result.items == []
    assert profiles.await_count == MAX_PAGE_PASSES
    assert result.nextCursor == _encode_cursor(ultima_examinada.accepted_at, ultima_examinada.id)


def test_seguidores_sin_mas_filas_no_consulta_otra_tanda():
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    rows = [_accepted_follow(uuid.uuid4(), target) for _ in range(5)]
    db = _mock_db(follow_pages=[rows])
    profiles = AsyncMock(side_effect=_profiles_except({str(rows[0].follower_id)}))

    with patch("app.routers.profiles.get_profiles_batch", profiles):
        result = asyncio.run(list_followers(target, None, _context(viewer), db))

    assert len(result.items) == 4
    assert result.nextCursor is None
    assert db.follow_limits.call_args_list == [call(21)]


def test_siguiendo_usa_al_seguido_como_otro_extremo():
    viewer = uuid.uuid4()
    followed = uuid.uuid4()
    db = _mock_db(
        follow_pages=[[_accepted_follow(viewer, followed)]],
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


def test_seguidores_salta_un_displayname_nulo_y_completa_con_el_siguiente(monkeypatch):
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    rows = [_accepted_follow(uuid.uuid4(), target) for _ in range(22)]
    db = _mock_db(follow_pages=[rows[:21], rows[20:22]])
    identity = MagicMock()
    identity.__aenter__.return_value = identity
    identity.post = AsyncMock(
        side_effect=[
            httpx.Response(
                200,
                json=[
                    {
                        "id": str(rows[0].follower_id),
                        "username": "@invalid",
                        "displayName": None,
                        "avatarUrl": None,
                    },
                    *[
                        {
                            "id": str(row.follower_id),
                            "username": "@visible",
                            "displayName": "Visible",
                            "avatarUrl": None,
                        }
                        for row in rows[1:20]
                    ],
                ],
            ),
            httpx.Response(
                200,
                json=[
                    {
                        "id": str(rows[20].follower_id),
                        "username": "@visible",
                        "displayName": "Visible",
                        "avatarUrl": None,
                    }
                ],
            ),
        ]
    )
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    monkeypatch.setattr(auth.httpx, "AsyncClient", lambda **_kwargs: identity)

    result = asyncio.run(list_followers(target, None, _context(viewer), db))

    assert [item.id for item in result.items] == [row.follower_id for row in rows[1:21]]
    assert result.nextCursor == _encode_cursor(rows[20].accepted_at, rows[20].id)
