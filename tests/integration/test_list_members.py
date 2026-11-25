import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.auth import AuthenticatedContext, get_current_user
from app.main import app
from app.models import Follow, FollowStatus, ListMember, UserList


@pytest.fixture
def actor():
    id_ = uuid.uuid4()
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedContext(
        sub=str(id_), role="USER", sid="test"
    )
    yield id_
    app.dependency_overrides.pop(get_current_user, None)


def follow(db, follower, status=FollowStatus.ACCEPTED, followee=None):
    followee = followee or uuid.uuid4()
    db.add(
        Follow(
            follower_id=follower,
            followee_id=followee,
            status=status,
            accepted_at=datetime.now(UTC) if status == FollowStatus.ACCEPTED else None,
        )
    )
    db.commit()
    return followee


def make_list(client, name):
    r = client.post("/lists", json={"name": name})
    assert r.status_code == 201
    return r.json()["id"]


def test_add_followed_user_to_two_lists(client, actor, db_session):
    target = follow(db_session, actor)
    a, b = make_list(client, "A"), make_list(client, "B")
    first = client.put(f"/lists/{a}/members/{target}")
    assert first.status_code == 201 and first.json() == {"member": True}
    again = client.put(f"/lists/{a}/members/{target}")
    assert again.status_code == 200 and again.json() == {"member": True}
    assert client.put(f"/lists/{b}/members/{target}").status_code == 201
    flags = {
        i["name"]: i["containsMember"]
        for i in client.get(f"/lists?member={target}").json()["items"]
    }
    assert flags == {"A": True, "B": True}
    plain = client.get("/lists").json()["items"]
    assert all(i["containsMember"] is None for i in plain)
    other = client.get(f"/lists?member={uuid.uuid4()}").json()["items"]
    assert all(i["containsMember"] is False for i in other)


def test_pending_follow_is_not_following(client, actor, db_session):
    target = follow(db_session, actor, status=FollowStatus.PENDING)
    list_id = make_list(client, "A")
    r = client.put(f"/lists/{list_id}/members/{target}")
    assert r.status_code == 409 and r.json()["detail"] == "NOT_FOLLOWING"


def test_not_followed_is_not_following(client, actor):
    list_id = make_list(client, "A")
    r = client.put(f"/lists/{list_id}/members/{uuid.uuid4()}")
    assert r.status_code == 409 and r.json()["detail"] == "NOT_FOLLOWING"


def test_cannot_add_self(client, actor):
    list_id = make_list(client, "A")
    assert client.put(f"/lists/{list_id}/members/{actor}").status_code == 400


def test_member_limit(client, actor, db_session):
    list_id = make_list(client, "A")
    targets = [follow(db_session, actor) for _ in range(101)]
    for t in targets[:100]:
        assert client.put(f"/lists/{list_id}/members/{t}").status_code == 201
    r = client.put(f"/lists/{list_id}/members/{targets[100]}")
    assert r.status_code == 409 and r.json()["detail"] == "LIST_MEMBER_LIMIT_REACHED"
    # Re-adding an existing member at the cap is still idempotent.
    assert client.put(f"/lists/{list_id}/members/{targets[0]}").status_code == 200


def test_remove_member_idempotent(client, actor, db_session):
    target = follow(db_session, actor)
    list_id = make_list(client, "A")
    client.put(f"/lists/{list_id}/members/{target}")
    for _ in range(2):
        r = client.delete(f"/lists/{list_id}/members/{target}")
        assert r.status_code == 204 and r.content == b""
    assert db_session.query(ListMember).count() == 0


def test_members_page_hydrated_newest_first(client, actor, db_session, monkeypatch):
    list_id = uuid.UUID(make_list(client, "A"))
    base = datetime.now(UTC)
    ids = [uuid.uuid4() for _ in range(3)]
    for i, id_ in enumerate(ids):
        db_session.add(
            ListMember(list_id=list_id, member_id=id_, added_at=base + timedelta(seconds=i))
        )
    db_session.commit()

    async def profiles(requested):
        return {
            str(i): {"username": f"u{i}"[:8], "displayName": "User", "avatarUrl": None}
            for i in requested
        }

    monkeypatch.setattr("app.routers.lists.get_profiles_batch", profiles)
    r = client.get(f"/lists/{list_id}/members")
    assert r.status_code == 200
    body = r.json()
    assert [i["id"] for i in body["items"]] == [str(i) for i in reversed(ids)]
    assert body["nextCursor"] is None
    assert {"id", "username", "displayName", "avatarUrl", "addedAt"} <= body["items"][0].keys()


def test_members_of_other_users_list_is_404(client, actor, db_session):
    foreign = UserList(owner_id=uuid.uuid4(), name="Ajena")
    db_session.add(foreign)
    db_session.commit()
    target = follow(db_session, actor)
    assert client.get(f"/lists/{foreign.id}/members").status_code == 404
    assert client.put(f"/lists/{foreign.id}/members/{target}").status_code == 404
    assert client.delete(f"/lists/{foreign.id}/members/{target}").status_code == 404


def test_delete_list_with_members_removes_member_rows(client, actor, db_session):
    target = follow(db_session, actor)
    list_id = make_list(client, "A")
    client.put(f"/lists/{list_id}/members/{target}")
    assert db_session.query(ListMember).count() == 1
    assert client.delete(f"/lists/{list_id}").status_code == 204
    db_session.expire_all()
    assert db_session.query(ListMember).count() == 0
