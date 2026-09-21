import uuid

from app.auth import AuthenticatedContext, get_current_user
from app.main import app
from app.models import Block, Follow
from tests.integration.identity_helper import create_verified_user, decode_user_id

AUTH_HEADER = {"Authorization": "Bearer test"}


def authenticated_as(user_id: uuid.UUID):
    def override():
        return AuthenticatedContext(sub=str(user_id), role="USER", sid=str(uuid.uuid4()))

    return override


def test_crea_follow_a_cuenta_publica(client):
    follower = create_verified_user()
    followee = create_verified_user()
    followee_id = decode_user_id(followee["access_token"])

    response = client.post(
        f"/follows/{followee_id}",
        headers={"Authorization": f"Bearer {follower['access_token']}"},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["follower_id"] == decode_user_id(follower["access_token"])
    assert body["followee_id"] == followee_id
    assert body["status"] == "ACCEPTED"
    assert body["accepted_at"] is not None


def test_repetir_follow_no_duplica(client):
    follower = create_verified_user()
    followee = create_verified_user()
    followee_id = decode_user_id(followee["access_token"])
    headers = {"Authorization": f"Bearer {follower['access_token']}"}

    first = client.post(f"/follows/{followee_id}", headers=headers)
    second = client.post(f"/follows/{followee_id}", headers=headers)

    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] == second.json()["id"]


def test_no_se_puede_seguir_a_uno_mismo(client):
    user = create_verified_user()
    own_id = decode_user_id(user["access_token"])

    response = client.post(
        f"/follows/{own_id}",
        headers={"Authorization": f"Bearer {user['access_token']}"},
    )

    assert response.status_code == 400


def test_rechaza_sin_token(client):
    response = client.post("/follows/00000000-0000-0000-0000-000000000000")

    assert response.status_code == 401


def test_rechaza_token_invalido(client):
    response = client.post(
        "/follows/00000000-0000-0000-0000-000000000000",
        headers={"Authorization": "Bearer un-token-invalido"},
    )

    assert response.status_code == 401


def test_unfollow_elimina_la_relacion(client):
    follower = create_verified_user()
    followee = create_verified_user()
    followee_id = decode_user_id(followee["access_token"])
    headers = {"Authorization": f"Bearer {follower['access_token']}"}

    client.post(f"/follows/{followee_id}", headers=headers)
    delete_response = client.delete(f"/follows/{followee_id}", headers=headers)

    assert delete_response.status_code == 200
    assert delete_response.json()["following"] is False

    recreate_response = client.post(f"/follows/{followee_id}", headers=headers)
    assert recreate_response.status_code == 201


def test_unfollow_sin_relacion_previa_devuelve_404(client):
    follower = create_verified_user()
    followee = create_verified_user()
    followee_id = decode_user_id(followee["access_token"])

    response = client.delete(
        f"/follows/{followee_id}",
        headers={"Authorization": f"Bearer {follower['access_token']}"},
    )

    assert response.status_code == 404


def test_unfollow_rechaza_sin_token(client):
    response = client.delete("/follows/00000000-0000-0000-0000-000000000000")

    assert response.status_code == 401


def test_bloqueado_no_puede_seguir_al_bloqueador(client, db_session):
    # 404 y no 403: un 403 confirmaria que la cuenta existe y delataria el bloqueo.
    blocker, blocked = uuid.uuid4(), uuid.uuid4()
    db_session.add(Block(blocker_id=blocker, blocked_id=blocked))
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(blocked)

    response = client.post(f"/follows/{blocker}", headers=AUTH_HEADER)

    assert response.status_code == 404
    assert db_session.query(Follow).count() == 0


def test_bloqueador_tampoco_puede_seguir_al_bloqueado(client, db_session):
    blocker, blocked = uuid.uuid4(), uuid.uuid4()
    db_session.add(Block(blocker_id=blocker, blocked_id=blocked))
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(blocker)

    response = client.post(f"/follows/{blocked}", headers=AUTH_HEADER)

    assert response.status_code == 404
    assert db_session.query(Follow).count() == 0
