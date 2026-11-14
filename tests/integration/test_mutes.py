import uuid
from datetime import UTC, datetime

import pytest

from app import auth
from app.auth import AuthenticatedContext, get_current_user
from app.main import app
from app.models import Follow, FollowStatus, Mute


@pytest.fixture
def actor(monkeypatch):
    id_ = uuid.uuid4()
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedContext(
        sub=str(id_), role="USER", sid="test"
    )
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "test-key")

    async def exists(_):
        return None

    monkeypatch.setattr("app.routers.mutes.assert_user_exists", exists)
    yield id_
    app.dependency_overrides.pop(get_current_user, None)


def test_mute_preserves_follow_and_filters_feed(client, db_session, actor):
    target = uuid.uuid4()
    db_session.add(
        Follow(
            follower_id=actor,
            followee_id=target,
            status=FollowStatus.ACCEPTED,
            accepted_at=datetime.now(UTC),
        )
    )
    db_session.commit()
    for _ in range(2):
        assert client.post(f"/mutes/{target}").status_code == 201
    assert db_session.query(Mute).count() == 1
    assert db_session.query(Follow).count() == 1
    page = client.get("/internal/feed-authors").json()
    assert str(target) not in page["authorIds"] and page["mutedAuthorIds"] == [str(target)]
    h = {"X-Internal-Api-Key": "test-key"}
    assert client.get(f"/internal/users/{actor}/muted/{target}", headers=h).json() == {
        "muted": True
    }
    assert client.get(f"/internal/users/{target}/muted/{actor}", headers=h).json() == {
        "muted": False
    }
    for _ in range(2):
        assert client.delete(f"/mutes/{target}").status_code == 200
    assert str(target) in client.get("/internal/feed-authors").json()["authorIds"]


def test_policy_requires_internal_key_and_self_is_rejected(client, actor):
    assert client.get(f"/internal/users/{actor}/muted/{uuid.uuid4()}").status_code == 401
    assert client.post(f"/mutes/{actor}").status_code == 400
    assert client.post("/mutes/not-uuid").status_code == 422
