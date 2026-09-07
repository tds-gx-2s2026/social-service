import uuid

from app.auth import AuthenticatedContext, get_current_user
from app.main import app
from app.models import Follow, FollowStatus


def test_unfollow_elimina_inmediatamente_y_devuelve_contadores(client, db_session):
    viewer = uuid.uuid4()
    target = uuid.uuid4()
    another_target = uuid.uuid4()
    another_follower = uuid.uuid4()
    db_session.add_all(
        [
            Follow(follower_id=viewer, followee_id=target, status=FollowStatus.ACCEPTED),
            Follow(
                follower_id=viewer,
                followee_id=another_target,
                status=FollowStatus.ACCEPTED,
            ),
            Follow(
                follower_id=another_follower,
                followee_id=target,
                status=FollowStatus.ACCEPTED,
            ),
        ]
    )
    db_session.commit()
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedContext(
        sub=str(viewer), role="USER", sid=str(uuid.uuid4())
    )

    response = client.delete(f"/follows/{target}", headers={"Authorization": "Bearer test"})

    assert response.status_code == 200
    assert response.json() == {
        "following": False,
        "viewerFollowingCount": 1,
        "targetFollowersCount": 1,
    }
    assert (
        db_session.query(Follow)
        .filter(Follow.follower_id == viewer, Follow.followee_id == target)
        .first()
        is None
    )
