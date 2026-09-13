import uuid

from app import auth
from app.models import Follow, FollowStatus, UserStats


def _create_pending_follow(db_session, follower_id, followee_id):
    db_session.add(
        Follow(follower_id=follower_id, followee_id=followee_id, status=FollowStatus.PENDING)
    )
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
    assert db_session.query(UserStats).filter(UserStats.user_id == followee).first() is None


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


def test_accept_pending_follows_con_api_key_correcta_acepta_y_actualiza_contadores(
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
    followee_stats = db_session.query(UserStats).filter(UserStats.user_id == followee).one()
    assert followee_stats.followers_count == 1
    follower_stats = db_session.query(UserStats).filter(UserStats.user_id == follower).one()
    assert follower_stats.following_count == 1
