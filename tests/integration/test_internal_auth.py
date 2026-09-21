import uuid

from app import auth
from app.follow_counts import follow_counts
from app.models import Block, Follow, FollowStatus


def _create_pending_follow(db_session, follower_id, followee_id):
    db_session.add(
        Follow(follower_id=follower_id, followee_id=followee_id, status=FollowStatus.PENDING)
    )
    db_session.commit()


def _create_accepted_follow(db_session, follower_id, followee_id):
    from datetime import UTC, datetime

    follow = Follow(
        follower_id=follower_id,
        followee_id=followee_id,
        status=FollowStatus.ACCEPTED,
        accepted_at=datetime.now(UTC),
    )
    db_session.add(follow)
    db_session.commit()


def _create_block(db_session, blocker_id, blocked_id):
    block = Block(blocker_id=blocker_id, blocked_id=blocked_id)
    db_session.add(block)
    db_session.commit()


def test_accept_pending_follows_sin_api_key_falla_401_y_no_muta_estado(
    client, db_session, monkeypatch
):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    follower = uuid.uuid4()
    followee = uuid.uuid4()
    _create_pending_follow(db_session, follower, followee)

    response = client.post(f"/internal/users/{followee}/accept-pending-follows")

    assert response.status_code == 401
    follow = db_session.query(Follow).filter(Follow.followee_id == followee).one()
    assert follow.status == FollowStatus.PENDING
    assert follow_counts(db_session, followee).followers == 0


def test_accept_pending_follows_con_api_key_incorrecta_falla_401_y_no_muta_estado(
    client, db_session, monkeypatch
):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    follower = uuid.uuid4()
    followee = uuid.uuid4()
    _create_pending_follow(db_session, follower, followee)

    response = client.post(
        f"/internal/users/{followee}/accept-pending-follows",
        headers={"X-Internal-Api-Key": "clave-equivocada"},
    )

    assert response.status_code == 401
    follow = db_session.query(Follow).filter(Follow.followee_id == followee).one()
    assert follow.status == FollowStatus.PENDING


def test_accept_pending_follows_sin_key_configurada_falla_cerrado_503(
    client, db_session, monkeypatch
):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "")
    followee = uuid.uuid4()

    response = client.post(f"/internal/users/{followee}/accept-pending-follows")

    assert response.status_code == 503


def test_accept_pending_follows_con_api_key_correcta_acepta_y_actualiza_contadores_derivados(
    client, db_session, monkeypatch
):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    follower = uuid.uuid4()
    followee = uuid.uuid4()
    _create_pending_follow(db_session, follower, followee)

    response = client.post(
        f"/internal/users/{followee}/accept-pending-follows",
        headers={"X-Internal-Api-Key": "service-secret"},
    )

    assert response.status_code == 200
    assert response.json() == {"accepted": 1}
    follow = db_session.query(Follow).filter(Follow.followee_id == followee).one()
    assert follow.status == FollowStatus.ACCEPTED
    assert follow.accepted_at is not None
    assert follow_counts(db_session, followee).followers == 1
    assert follow_counts(db_session, follower).following == 1


def test_delete_user_sin_api_key_falla_401_y_no_muta_estado(client, db_session, monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    user = uuid.uuid4()
    other = uuid.uuid4()
    _create_accepted_follow(db_session, user, other)

    response = client.post(f"/internal/users/{user}/deleted")

    assert response.status_code == 401
    follow = db_session.query(Follow).filter(Follow.follower_id == user).one()
    assert follow.status == FollowStatus.ACCEPTED


def test_delete_user_con_api_key_incorrecta_falla_401_y_no_muta_estado(
    client, db_session, monkeypatch
):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    user = uuid.uuid4()
    other = uuid.uuid4()
    _create_accepted_follow(db_session, user, other)

    response = client.post(
        f"/internal/users/{user}/deleted",
        headers={"X-Internal-Api-Key": "clave-equivocada"},
    )

    assert response.status_code == 401
    follow = db_session.query(Follow).filter(Follow.follower_id == user).one()
    assert follow.status == FollowStatus.ACCEPTED


def test_delete_user_sin_key_configurada_falla_cerrado_503(client, db_session, monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "")
    user = uuid.uuid4()

    response = client.post(f"/internal/users/{user}/deleted")

    assert response.status_code == 503


def test_delete_user_borra_relaciones_bidireccionales(client, db_session, monkeypatch):
    """Verifica que el usuario como follower y como followee son borrados."""
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    user = uuid.uuid4()
    other1 = uuid.uuid4()
    other2 = uuid.uuid4()
    other3 = uuid.uuid4()

    # El usuario sigue a other1 y other2
    _create_accepted_follow(db_session, user, other1)
    _create_accepted_follow(db_session, user, other2)

    # other3 sigue al usuario
    _create_accepted_follow(db_session, other3, user)

    response = client.post(
        f"/internal/users/{user}/deleted",
        headers={"X-Internal-Api-Key": "service-secret"},
    )

    assert response.status_code == 200
    assert response.json() == {"deletedFollows": 3}

    # Verificar que todas las relaciones del usuario fueron borradas
    remaining_follows = (
        db_session.query(Follow)
        .filter((Follow.follower_id == user) | (Follow.followee_id == user))
        .all()
    )
    assert len(remaining_follows) == 0


def test_delete_user_borra_pending_y_accepted(client, db_session, monkeypatch):
    """Verifica que se borran relaciones tanto PENDING como ACCEPTED."""
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    user = uuid.uuid4()
    other1 = uuid.uuid4()
    other2 = uuid.uuid4()

    # El usuario tiene una solicitud PENDING a other1
    _create_pending_follow(db_session, user, other1)

    # El usuario tiene una relacion ACCEPTED con other2
    _create_accepted_follow(db_session, user, other2)

    response = client.post(
        f"/internal/users/{user}/deleted",
        headers={"X-Internal-Api-Key": "service-secret"},
    )

    assert response.status_code == 200
    assert response.json() == {"deletedFollows": 2}

    remaining_follows = db_session.query(Follow).all()
    assert len(remaining_follows) == 0


def test_delete_user_deja_blocks_intactos(client, db_session, monkeypatch):
    """Verifica que blocks no son afectados."""
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    user = uuid.uuid4()
    other = uuid.uuid4()

    # El usuario sigue a other
    _create_accepted_follow(db_session, user, other)

    # El usuario bloquea a other
    _create_block(db_session, user, other)

    response = client.post(
        f"/internal/users/{user}/deleted",
        headers={"X-Internal-Api-Key": "service-secret"},
    )

    assert response.status_code == 200
    assert response.json() == {"deletedFollows": 1}

    # El block debe seguir existiendo
    blocks = db_session.query(Block).all()
    assert len(blocks) == 1
    assert blocks[0].blocker_id == user
    assert blocks[0].blocked_id == other


def test_delete_user_es_idempotente(client, db_session, monkeypatch):
    """Verifica que llamar dos veces devuelve 200 y la segunda vez borra 0."""
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")
    user = uuid.uuid4()
    other = uuid.uuid4()

    # Crear una relacion
    _create_accepted_follow(db_session, user, other)

    # Primera llamada debe borrar 1
    response1 = client.post(
        f"/internal/users/{user}/deleted",
        headers={"X-Internal-Api-Key": "service-secret"},
    )

    assert response1.status_code == 200
    assert response1.json() == {"deletedFollows": 1}

    # Segunda llamada debe borrar 0
    response2 = client.post(
        f"/internal/users/{user}/deleted",
        headers={"X-Internal-Api-Key": "service-secret"},
    )

    assert response2.status_code == 200
    assert response2.json() == {"deletedFollows": 0}


def test_delete_user_uuid_malformado_devuelve_422(client, monkeypatch):
    """Verifica que un user_id que no es UUID válido devuelve 422 (no 500)."""
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "service-secret")

    response = client.post(
        "/internal/users/not-a-uuid/deleted",
        headers={"X-Internal-Api-Key": "service-secret"},
    )

    assert response.status_code == 422
