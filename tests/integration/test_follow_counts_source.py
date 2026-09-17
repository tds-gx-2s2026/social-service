import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import AsyncMock

from sqlalchemy import inspect

from app.auth import AuthenticatedContext, get_current_user
from app.follow_counts import FollowCounts, follow_counts
from app.main import app
from app.models import Follow, FollowStatus
from app.routers import follows, profiles


def test_la_migracion_retira_la_proyeccion_mutable(db_session):
    assert inspect(db_session.get_bind()).has_table("user_stats") is False


def test_los_contadores_siguen_relaciones_aceptadas_y_su_limpieza(db_session):
    user = uuid.uuid4()
    accepted_follower = uuid.uuid4()
    pending_follower = uuid.uuid4()
    followed = uuid.uuid4()
    accepted_incoming = Follow(
        follower_id=accepted_follower,
        followee_id=user,
        status=FollowStatus.ACCEPTED,
    )
    db_session.add_all(
        [
            accepted_incoming,
            Follow(
                follower_id=pending_follower,
                followee_id=user,
                status=FollowStatus.PENDING,
            ),
            Follow(
                follower_id=user,
                followee_id=followed,
                status=FollowStatus.ACCEPTED,
            ),
        ]
    )
    db_session.commit()

    assert follow_counts(db_session, user) == FollowCounts(followers=1, following=1)

    # Es la misma operación de datos que usarán bloqueo y eliminación de cuenta:
    # al desaparecer el follow no existe una segunda proyección para reconciliar.
    db_session.delete(accepted_incoming)
    db_session.commit()

    assert follow_counts(db_session, user) == FollowCounts(followers=0, following=1)


def test_e2e_follow_refresh_unfollow_refleja_contadores_reales(client, monkeypatch):
    viewer = uuid.uuid4()
    target = uuid.uuid4()
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedContext(
        sub=str(viewer), role="USER", sid=str(uuid.uuid4())
    )
    monkeypatch.setattr(follows, "get_user_privacy", AsyncMock(return_value=False))
    monkeypatch.setattr(profiles, "get_user_privacy", AsyncMock(return_value=False))

    follow_response = client.post(f"/follows/{target}", headers={"Authorization": "Bearer test"})
    followed_profile = client.get(
        f"/profiles/{target}/social", headers={"Authorization": "Bearer test"}
    )
    unfollow_response = client.delete(
        f"/follows/{target}", headers={"Authorization": "Bearer test"}
    )
    refreshed_profile = client.get(
        f"/profiles/{target}/social", headers={"Authorization": "Bearer test"}
    )

    assert follow_response.status_code == 201
    assert followed_profile.status_code == 200
    assert followed_profile.json()["followersCount"] == 1
    assert unfollow_response.status_code == 200
    assert unfollow_response.json()["targetFollowersCount"] == 0
    assert refreshed_profile.status_code == 200
    assert refreshed_profile.json()["followersCount"] == 0


def test_dos_follow_simultaneos_son_idempotentes_en_postgres(client, db_session, monkeypatch):
    viewer = uuid.uuid4()
    target = uuid.uuid4()
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedContext(
        sub=str(viewer), role="USER", sid=str(uuid.uuid4())
    )
    both_passed_existence_check = Barrier(2)

    async def synchronize_after_existence_check(_user_id: str) -> bool:
        both_passed_existence_check.wait(timeout=5)
        return False

    monkeypatch.setattr(follows, "get_user_privacy", synchronize_after_existence_check)

    def follow_once():
        return client.post(f"/follows/{target}", headers={"Authorization": "Bearer test"})

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda _attempt: follow_once(), range(2)))

    assert [response.status_code for response in responses] == [201, 201]
    assert responses[0].json()["id"] == responses[1].json()["id"]
    assert (
        db_session.query(Follow)
        .filter(Follow.follower_id == viewer, Follow.followee_id == target)
        .count()
        == 1
    )
    assert follow_counts(db_session, target).followers == 1
