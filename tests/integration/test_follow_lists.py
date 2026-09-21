import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

from app.auth import AuthenticatedContext, get_current_user
from app.main import app
from app.models import Block, Follow, FollowStatus

AUTH_HEADER = {"Authorization": "Bearer test"}


def authenticated_as(user_id: uuid.UUID):
    def override():
        return AuthenticatedContext(sub=str(user_id), role="USER", sid=str(uuid.uuid4()))

    return override


async def _fake_profiles(ids: list[str]) -> dict:
    return {
        item_id: {
            "id": item_id,
            "username": f"@{item_id[:8]}",
            "displayName": f"User {item_id[:8]}",
            "avatarUrl": None,
        }
        for item_id in ids
    }


def _mock_profiles(monkeypatch):
    monkeypatch.setattr(
        "app.routers.profiles.get_profiles_batch", AsyncMock(side_effect=_fake_profiles)
    )


def test_lista_seguidores_incluye_perfil_y_estado_del_viewer(client, db_session, monkeypatch):
    target = uuid.uuid4()
    follower = uuid.uuid4()
    db_session.add(
        Follow(
            follower_id=follower,
            followee_id=target,
            status=FollowStatus.ACCEPTED,
            accepted_at=datetime.now(UTC),
        )
    )
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(target)
    _mock_profiles(monkeypatch)

    response = client.get(f"/profiles/{target}/followers", headers=AUTH_HEADER)

    assert response.status_code == 200
    body = response.json()
    assert body["nextCursor"] is None
    assert len(body["items"]) == 1
    item = body["items"][0]
    assert item["id"] == str(follower)
    assert item["username"] == f"@{str(follower)[:8]}"
    assert item["viewerFollowStatus"] == "NONE"


def test_lista_seguidores_excluye_pendientes(client, db_session, monkeypatch):
    target = uuid.uuid4()
    accepted = uuid.uuid4()
    pending = uuid.uuid4()
    db_session.add_all(
        [
            Follow(
                follower_id=accepted,
                followee_id=target,
                status=FollowStatus.ACCEPTED,
                accepted_at=datetime.now(UTC),
            ),
            Follow(follower_id=pending, followee_id=target, status=FollowStatus.PENDING),
        ]
    )
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(target)
    _mock_profiles(monkeypatch)

    response = client.get(f"/profiles/{target}/followers", headers=AUTH_HEADER)

    ids = {item["id"] for item in response.json()["items"]}
    assert ids == {str(accepted)}


def test_lista_seguidores_pagina_de_a_20_con_cursor_estable(client, db_session, monkeypatch):
    target = uuid.uuid4()
    followers = [uuid.uuid4() for _ in range(25)]
    base = datetime(2024, 1, 1, tzinfo=UTC)
    db_session.add_all(
        [
            Follow(
                follower_id=follower_id,
                followee_id=target,
                status=FollowStatus.ACCEPTED,
                accepted_at=base + timedelta(seconds=i),
            )
            for i, follower_id in enumerate(followers)
        ]
    )
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(target)
    _mock_profiles(monkeypatch)

    first = client.get(f"/profiles/{target}/followers", headers=AUTH_HEADER)
    first_body = first.json()
    assert first.status_code == 200
    assert len(first_body["items"]) == 20
    assert first_body["nextCursor"] is not None
    expected_first_page = {str(followers[i]) for i in range(24, 4, -1)}
    assert {item["id"] for item in first_body["items"]} == expected_first_page

    second = client.get(
        f"/profiles/{target}/followers",
        params={"cursor": first_body["nextCursor"]},
        headers=AUTH_HEADER,
    )
    second_body = second.json()
    assert second.status_code == 200
    assert len(second_body["items"]) == 5
    assert second_body["nextCursor"] is None
    expected_second_page = {str(followers[i]) for i in range(4, -1, -1)}
    assert {item["id"] for item in second_body["items"]} == expected_second_page
    assert expected_first_page.isdisjoint(expected_second_page)


def test_lista_seguidores_excluye_usuarios_bloqueados(client, db_session, monkeypatch):
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    visible_follower = uuid.uuid4()
    blocked_follower = uuid.uuid4()
    db_session.add_all(
        [
            Follow(
                follower_id=visible_follower,
                followee_id=target,
                status=FollowStatus.ACCEPTED,
                accepted_at=datetime.now(UTC),
            ),
            Follow(
                follower_id=blocked_follower,
                followee_id=target,
                status=FollowStatus.ACCEPTED,
                accepted_at=datetime.now(UTC),
            ),
            Block(blocker_id=viewer, blocked_id=blocked_follower),
        ]
    )
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(viewer)
    _mock_profiles(monkeypatch)

    response = client.get(f"/profiles/{target}/followers", headers=AUTH_HEADER)

    ids = {item["id"] for item in response.json()["items"]}
    assert ids == {str(visible_follower)}


def test_lista_devuelve_404_si_hay_bloqueo_con_el_dueño_del_perfil(client, db_session, monkeypatch):
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    db_session.add(Block(blocker_id=target, blocked_id=viewer))
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(viewer)
    _mock_profiles(monkeypatch)

    response = client.get(f"/profiles/{target}/followers", headers=AUTH_HEADER)

    assert response.status_code == 404


def test_lista_seguidores_marca_self_cuando_el_viewer_aparece_en_la_lista(
    client, db_session, monkeypatch
):
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    db_session.add(
        Follow(
            follower_id=viewer,
            followee_id=target,
            status=FollowStatus.ACCEPTED,
            accepted_at=datetime.now(UTC),
        )
    )
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(viewer)
    _mock_profiles(monkeypatch)

    response = client.get(f"/profiles/{target}/followers", headers=AUTH_HEADER)

    item = response.json()["items"][0]
    assert item["id"] == str(viewer)
    assert item["viewerFollowStatus"] == "SELF"


def test_lista_seguidos_devuelve_las_cuentas_que_sigue(client, db_session, monkeypatch):
    viewer = uuid.uuid4()
    followed = uuid.uuid4()
    db_session.add(
        Follow(
            follower_id=viewer,
            followee_id=followed,
            status=FollowStatus.ACCEPTED,
            accepted_at=datetime.now(UTC),
        )
    )
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(viewer)
    _mock_profiles(monkeypatch)

    response = client.get(f"/profiles/{viewer}/following", headers=AUTH_HEADER)

    body = response.json()
    assert len(body["items"]) == 1
    assert body["items"][0]["id"] == str(followed)
    assert body["items"][0]["viewerFollowStatus"] == "ACCEPTED"


def test_lista_seguidores_requiere_bearer(client):
    response = client.get(f"/profiles/{uuid.uuid4()}/followers")

    assert response.status_code == 401


def test_lista_seguidores_cursor_invalido_devuelve_400(client, db_session):
    target = uuid.uuid4()
    app.dependency_overrides[get_current_user] = authenticated_as(target)

    response = client.get(
        f"/profiles/{target}/followers", params={"cursor": "abc"}, headers=AUTH_HEADER
    )

    assert response.status_code == 400


def _accepted(followers, target, base):
    return [
        Follow(
            follower_id=follower_id,
            followee_id=target,
            status=FollowStatus.ACCEPTED,
            accepted_at=base + timedelta(seconds=i),
        )
        for i, follower_id in enumerate(followers)
    ]


def _paginar(client, target):
    first = client.get(f"/profiles/{target}/followers", headers=AUTH_HEADER).json()
    second = client.get(
        f"/profiles/{target}/followers",
        params={"cursor": first["nextCursor"]},
        headers=AUTH_HEADER,
    ).json()
    return first, second


def test_lista_seguidores_completa_20_con_bloqueados_al_inicio(client, db_session, monkeypatch):
    """Los bloqueos se filtran antes del limite: la pagina sigue trayendo 20 visibles."""
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    followers = [uuid.uuid4() for _ in range(25)]
    db_session.add_all(_accepted(followers, target, datetime(2024, 1, 1, tzinfo=UTC)))
    db_session.add_all(
        [
            Block(blocker_id=viewer, blocked_id=followers[24]),
            Block(blocker_id=viewer, blocked_id=followers[23]),
            Block(blocker_id=followers[22], blocked_id=viewer),
        ]
    )
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(viewer)
    _mock_profiles(monkeypatch)

    first, second = _paginar(client, target)

    assert len(first["items"]) == 20
    assert len(second["items"]) == 2
    assert second["nextCursor"] is None
    ids = [item["id"] for item in first["items"] + second["items"]]
    assert len(ids) == len(set(ids))
    assert set(ids) == {str(follower_id) for follower_id in followers[:22]}


def test_lista_seguidores_completa_20_si_identity_omite_perfiles(client, db_session, monkeypatch):
    """Cuentas suspendidas o eliminadas: se completa la pagina con otra tanda de follows."""
    target = uuid.uuid4()
    viewer = uuid.uuid4()
    followers = [uuid.uuid4() for _ in range(25)]
    db_session.add_all(_accepted(followers, target, datetime(2024, 1, 1, tzinfo=UTC)))
    db_session.commit()
    sin_perfil = {str(follower_id) for follower_id in followers[22:]}

    async def _profiles_activos(ids: list[str]) -> dict:
        return await _fake_profiles([item_id for item_id in ids if item_id not in sin_perfil])

    app.dependency_overrides[get_current_user] = authenticated_as(viewer)
    monkeypatch.setattr(
        "app.routers.profiles.get_profiles_batch", AsyncMock(side_effect=_profiles_activos)
    )

    first, second = _paginar(client, target)

    assert len(first["items"]) == 20
    assert len(second["items"]) == 2
    assert second["nextCursor"] is None
    ids = [item["id"] for item in first["items"] + second["items"]]
    assert len(ids) == len(set(ids))
    assert set(ids) == {str(follower_id) for follower_id in followers[:22]}
