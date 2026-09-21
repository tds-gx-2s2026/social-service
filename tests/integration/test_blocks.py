import uuid
from unittest.mock import AsyncMock, patch

from app.auth import AuthenticatedContext, get_current_user
from app.main import app
from app.models import Block, Follow, FollowStatus

AUTH_HEADER = {"Authorization": "Bearer test"}


def authenticated_as(user_id: uuid.UUID):
    def override():
        return AuthenticatedContext(sub=str(user_id), role="USER", sid=str(uuid.uuid4()))

    return override


def _exists():
    return patch("app.routers.blocks.assert_user_exists", new=AsyncMock(return_value=None))


def test_bloquear_crea_el_bloqueo(client, db_session):
    blocker, target = uuid.uuid4(), uuid.uuid4()
    app.dependency_overrides[get_current_user] = authenticated_as(blocker)

    with _exists():
        response = client.post(f"/blocks/{target}", headers=AUTH_HEADER)

    assert response.status_code == 201
    assert response.json()["blocked_id"] == str(target)
    assert db_session.query(Block).filter(Block.blocker_id == blocker).count() == 1


def test_bloquear_elimina_follows_en_ambas_direcciones_y_ambos_estados(client, db_session):
    blocker, target = uuid.uuid4(), uuid.uuid4()
    otro = uuid.uuid4()
    db_session.add_all(
        [
            Follow(follower_id=blocker, followee_id=target, status=FollowStatus.ACCEPTED),
            Follow(follower_id=target, followee_id=blocker, status=FollowStatus.PENDING),
            Follow(follower_id=blocker, followee_id=otro, status=FollowStatus.ACCEPTED),
        ]
    )
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(blocker)

    with _exists():
        response = client.post(f"/blocks/{target}", headers=AUTH_HEADER)

    assert response.status_code == 201
    db_session.expire_all()
    pares = {(f.follower_id, f.followee_id) for f in db_session.query(Follow).all()}
    assert pares == {(blocker, otro)}


def test_bloquear_dos_veces_es_idempotente(client, db_session):
    blocker, target = uuid.uuid4(), uuid.uuid4()
    app.dependency_overrides[get_current_user] = authenticated_as(blocker)

    with _exists():
        first = client.post(f"/blocks/{target}", headers=AUTH_HEADER)
        second = client.post(f"/blocks/{target}", headers=AUTH_HEADER)

    assert first.json()["id"] == second.json()["id"]
    assert db_session.query(Block).count() == 1


def test_rebloquear_limpia_un_follow_que_sobrevivio_al_bloqueo(client, db_session):
    # El lock del par ya no deja que se arme este estado -lo cubre
    # test_blocks_follow_race.py-, pero pueden quedar filas de antes del lock.
    # El borrado corre tambien en el camino idempotente, asi que volver a
    # bloquear las sanea.
    blocker, target = uuid.uuid4(), uuid.uuid4()
    db_session.add_all(
        [
            Block(blocker_id=blocker, blocked_id=target),
            Follow(follower_id=target, followee_id=blocker, status=FollowStatus.ACCEPTED),
        ]
    )
    db_session.commit()
    previo = db_session.query(Block).one().id
    app.dependency_overrides[get_current_user] = authenticated_as(blocker)

    with _exists():
        response = client.post(f"/blocks/{target}", headers=AUTH_HEADER)

    assert response.status_code == 201
    assert response.json()["id"] == str(previo)
    db_session.expire_all()
    assert db_session.query(Block).count() == 1
    assert db_session.query(Follow).count() == 0


def test_no_se_puede_bloquear_a_si_mismo(client):
    blocker = uuid.uuid4()
    app.dependency_overrides[get_current_user] = authenticated_as(blocker)

    with _exists():
        response = client.post(f"/blocks/{blocker}", headers=AUTH_HEADER)

    assert response.status_code == 400


def test_bloquear_usuario_inexistente_devuelve_404(client):
    from fastapi import HTTPException

    blocker, target = uuid.uuid4(), uuid.uuid4()
    app.dependency_overrides[get_current_user] = authenticated_as(blocker)

    with patch(
        "app.routers.blocks.assert_user_exists",
        new=AsyncMock(side_effect=HTTPException(status_code=404, detail="User not found")),
    ):
        response = client.post(f"/blocks/{target}", headers=AUTH_HEADER)

    assert response.status_code == 404


def test_bloquear_requiere_bearer(client):
    response = client.post(f"/blocks/{uuid.uuid4()}")

    assert response.status_code == 401


def test_un_bloqueo_durante_el_lookup_de_privacidad_corta_el_follow(client, db_session):
    # get_user_privacy es una ida y vuelta HTTP con la transaccion abierta. El
    # side_effect confirma el bloqueo justo ahi, que es exactamente lo que hace
    # el otro usuario en la carrera: sin el re-chequeo tardio el INSERT pasaba y
    # quedaban bloqueo y follow vivos a la vez.
    follower, target = uuid.uuid4(), uuid.uuid4()
    app.dependency_overrides[get_current_user] = authenticated_as(follower)

    async def bloquear_durante_el_await(_user_id):
        db_session.add(Block(blocker_id=target, blocked_id=follower))
        db_session.commit()
        return False

    with patch(
        "app.routers.follows.get_user_privacy",
        new=AsyncMock(side_effect=bloquear_durante_el_await),
    ):
        response = client.post(f"/follows/{target}", headers=AUTH_HEADER)

    assert response.status_code == 404
    assert response.json()["detail"] == "User not found"
    db_session.expire_all()
    assert db_session.query(Follow).count() == 0


def test_desbloquear_elimina_el_bloqueo(client, db_session):
    blocker, target = uuid.uuid4(), uuid.uuid4()
    db_session.add(Block(blocker_id=blocker, blocked_id=target))
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(blocker)

    response = client.delete(f"/blocks/{target}", headers=AUTH_HEADER)

    assert response.status_code == 200
    assert response.json() == {"blocked": False}
    assert db_session.query(Block).count() == 0


def test_desbloquear_no_restaura_los_follows(client, db_session):
    # CA.3 elimina la relacion; el desbloqueo no la resucita, volver a seguir
    # tiene que ser una accion deliberada del usuario. Se bloquea por la API
    # para que los follows existan antes y los borre el propio bloqueo.
    blocker, target = uuid.uuid4(), uuid.uuid4()
    db_session.add_all(
        [
            Follow(follower_id=blocker, followee_id=target, status=FollowStatus.ACCEPTED),
            Follow(follower_id=target, followee_id=blocker, status=FollowStatus.ACCEPTED),
        ]
    )
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(blocker)

    with _exists():
        assert client.post(f"/blocks/{target}", headers=AUTH_HEADER).status_code == 201
    db_session.expire_all()
    assert db_session.query(Follow).count() == 0

    assert client.delete(f"/blocks/{target}", headers=AUTH_HEADER).status_code == 200

    db_session.expire_all()
    assert db_session.query(Follow).count() == 0
    assert db_session.query(Block).count() == 0


def test_desbloquear_sin_bloqueo_previo_devuelve_404(client):
    blocker, target = uuid.uuid4(), uuid.uuid4()
    app.dependency_overrides[get_current_user] = authenticated_as(blocker)

    response = client.delete(f"/blocks/{target}", headers=AUTH_HEADER)

    assert response.status_code == 404


def test_desbloquear_solo_afecta_al_bloqueo_propio(client, db_session):
    # Un bloqueo en la direccion contraria no es mio y no puedo levantarlo.
    viewer, other = uuid.uuid4(), uuid.uuid4()
    db_session.add(Block(blocker_id=other, blocked_id=viewer))
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(viewer)

    response = client.delete(f"/blocks/{other}", headers=AUTH_HEADER)

    assert response.status_code == 404
    assert db_session.query(Block).count() == 1
