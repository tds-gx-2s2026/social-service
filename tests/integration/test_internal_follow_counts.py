import uuid
from datetime import UTC, datetime

from app import auth
from app.models import Follow, FollowStatus

KEY_HEADER = {"X-Internal-Api-Key": "test-key"}


def _follow(db_session, follower_id, followee_id, status):
    db_session.add(
        Follow(
            follower_id=follower_id,
            followee_id=followee_id,
            status=status,
            accepted_at=datetime.now(UTC) if status == FollowStatus.ACCEPTED else None,
        )
    )
    db_session.commit()


def test_cuenta_solo_follows_aceptados(client, db_session, monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "test-key")
    user, a, b, c = (uuid.uuid4() for _ in range(4))
    _follow(db_session, a, user, FollowStatus.ACCEPTED)
    _follow(db_session, b, user, FollowStatus.ACCEPTED)
    # Una solicitud pendiente a una cuenta privada no es un seguidor todavia.
    _follow(db_session, c, user, FollowStatus.PENDING)
    _follow(db_session, user, a, FollowStatus.ACCEPTED)

    response = client.get(f"/internal/users/{user}/follow-counts", headers=KEY_HEADER)

    assert response.status_code == 200
    assert response.json() == {"followers": 2, "following": 1}


def test_usuario_sin_relaciones_devuelve_ceros(client, monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "test-key")

    response = client.get(f"/internal/users/{uuid.uuid4()}/follow-counts", headers=KEY_HEADER)

    # Un id sin relaciones no es un 404: si el usuario existe lo decide identity.
    assert response.status_code == 200
    assert response.json() == {"followers": 0, "following": 0}


def test_sin_api_key_responde_401(client, monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "test-key")

    response = client.get(f"/internal/users/{uuid.uuid4()}/follow-counts")

    assert response.status_code == 401


def test_con_api_key_incorrecta_responde_401(client, monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "test-key")

    response = client.get(
        f"/internal/users/{uuid.uuid4()}/follow-counts",
        headers={"X-Internal-Api-Key": "clave-equivocada"},
    )

    assert response.status_code == 401


def test_id_que_no_es_uuid_responde_422(client, monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "test-key")

    response = client.get("/internal/users/no-es-un-uuid/follow-counts", headers=KEY_HEADER)

    assert response.status_code == 422
