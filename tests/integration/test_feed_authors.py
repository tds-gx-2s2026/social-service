import uuid

from app.auth import AuthenticatedContext, get_current_user
from app.main import app
from app.models import Block, Follow, FollowStatus


def authenticated_as(user_id: uuid.UUID):
    def override():
        return AuthenticatedContext(sub=str(user_id), role="USER", sid=str(uuid.uuid4()))

    return override


def test_feed_authors_devuelve_solo_follows_aceptados_no_bloqueados(client, db_session):
    viewer = uuid.uuid4()
    accepted = uuid.uuid4()
    pending = uuid.uuid4()
    blocked = uuid.uuid4()
    db_session.add_all(
        [
            Follow(follower_id=viewer, followee_id=accepted, status=FollowStatus.ACCEPTED),
            Follow(follower_id=viewer, followee_id=pending, status=FollowStatus.PENDING),
            Follow(follower_id=viewer, followee_id=blocked, status=FollowStatus.ACCEPTED),
            Block(blocker_id=blocked, blocked_id=viewer),
        ]
    )
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(viewer)

    response = client.get("/internal/feed-authors", headers={"Authorization": "Bearer test"})

    assert response.status_code == 200
    assert response.json()["authorIds"] == [str(accepted)]
    assert str(pending) not in response.json()["suggestionIds"]
    assert str(blocked) not in response.json()["suggestionIds"]


def test_feed_authors_sugiere_cuentas_populares_no_seguidas(client, db_session):
    viewer = uuid.uuid4()
    popular = uuid.uuid4()
    other_follower = uuid.uuid4()
    db_session.add(
        Follow(follower_id=other_follower, followee_id=popular, status=FollowStatus.ACCEPTED)
    )
    db_session.commit()
    app.dependency_overrides[get_current_user] = authenticated_as(viewer)

    response = client.get("/internal/feed-authors", headers={"Authorization": "Bearer test"})

    assert response.status_code == 200
    assert response.json() == {
        "authorIds": [],
        "suggestionIds": [str(popular)],
        "mutedAuthorIds": [],
    }


def test_feed_authors_requiere_bearer(client):
    response = client.get("/internal/feed-authors")

    assert response.status_code == 401
