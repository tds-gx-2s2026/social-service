"""CA.3: quien deja de ser seguido, es bloqueado o se da de baja sale de las listas."""

import asyncio
import threading
import uuid
from datetime import UTC, datetime

import pytest
from fastapi import Response

from app import auth
from app.auth import AuthenticatedContext, get_current_user
from app.main import app
from app.models import Follow, FollowStatus, ListMember, UserList
from app.routers import lists as lists_module
from app.routers.follows import delete_follow
from app.routers.lists import add_member


@pytest.fixture
def actor(monkeypatch):
    id_ = uuid.uuid4()
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedContext(
        sub=str(id_), role="USER", sid="test"
    )
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "test-key")

    async def exists(_):
        return None

    monkeypatch.setattr("app.routers.blocks.assert_user_exists", exists)
    yield id_
    app.dependency_overrides.pop(get_current_user, None)


def _follow(db, follower, followee):
    db.add(
        Follow(
            follower_id=follower,
            followee_id=followee,
            status=FollowStatus.ACCEPTED,
            accepted_at=datetime.now(UTC),
        )
    )
    db.commit()


def _list_with(db, owner, *members):
    row = UserList(owner_id=owner, name=f"l-{uuid.uuid4().hex[:8]}")
    db.add(row)
    db.flush()
    db.add_all([ListMember(list_id=row.id, member_id=m) for m in members])
    db.commit()
    return row.id


def _members(db, list_id):
    db.expire_all()
    return {m.member_id for m in db.query(ListMember).filter(ListMember.list_id == list_id)}


def test_unfollow_removes_from_owner_lists_only(client, actor, db_session):
    target, other = uuid.uuid4(), uuid.uuid4()
    _follow(db_session, actor, target)
    mine = _list_with(db_session, actor, target)
    mine2 = _list_with(db_session, actor, target)
    theirs = _list_with(db_session, other, target)

    assert client.delete(f"/follows/{target}").status_code == 200

    assert _members(db_session, mine) == set()
    assert _members(db_session, mine2) == set()
    assert _members(db_session, theirs) == {target}
    assert client.delete(f"/follows/{target}").status_code == 404


def test_block_removes_both_directions(client, actor, db_session):
    target = uuid.uuid4()
    mine = _list_with(db_session, actor, target)
    theirs = _list_with(db_session, target, actor)

    assert client.post(f"/blocks/{target}").status_code == 201

    assert _members(db_session, mine) == set()
    assert _members(db_session, theirs) == set()


def test_block_when_already_blocked_still_cleans(client, actor, db_session):
    target = uuid.uuid4()
    assert client.post(f"/blocks/{target}").status_code == 201
    mine = _list_with(db_session, actor, target)
    theirs = _list_with(db_session, target, actor)

    assert client.post(f"/blocks/{target}").status_code == 201

    assert _members(db_session, mine) == set()
    assert _members(db_session, theirs) == set()


def test_account_deletion_removes_lists_and_memberships(client, db_session, monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "test-key")
    user, other = uuid.uuid4(), uuid.uuid4()
    own = _list_with(db_session, user, other)
    foreign = _list_with(db_session, other, user)
    h = {"X-Internal-Api-Key": "test-key"}

    assert client.post(f"/internal/users/{user}/deleted", headers=h).status_code == 200

    db_session.expire_all()
    assert db_session.query(UserList).filter(UserList.id == own).count() == 0
    assert db_session.query(UserList).filter(UserList.id == foreign).count() == 1
    assert _members(db_session, own) == set()
    assert _members(db_session, foreign) == set()
    assert client.post(f"/internal/users/{user}/deleted", headers=h).status_code == 200


def test_put_member_vs_unfollow_race_leaves_no_orphan(db_session, session_factory, monkeypatch):
    owner, target = uuid.uuid4(), uuid.uuid4()
    _follow(db_session, owner, target)
    list_id = _list_with(db_session, owner)

    put_checked_follow = threading.Event()
    original_count = lists_module._member_count

    def count_then_yield(db, lid):
        # Corre dentro de la seccion con locks, justo despues del chequeo de follow.
        result = original_count(db, lid)
        put_checked_follow.set()
        # Ventana para que el unfollow arranque; con el lock del par espera.
        threading.Event().wait(1.0)
        return result

    monkeypatch.setattr(lists_module, "_member_count", count_then_yield)
    ctx = AuthenticatedContext(sub=str(owner), role="USER", sid="s")
    errors: list[BaseException] = []

    def put():
        session = session_factory()
        try:
            add_member(list_id, target, Response(), ctx, session)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            session.close()

    def unfollow():
        put_checked_follow.wait()
        session = session_factory()
        try:
            asyncio.run(delete_follow(user_id=target, current_user=ctx, db=session))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            session.close()

    threads = [threading.Thread(target=put), threading.Thread(target=unfollow)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    assert not any(t.is_alive() for t in threads)

    assert not errors
    db_session.expire_all()
    accepted = (
        db_session.query(Follow)
        .filter(
            Follow.follower_id == owner,
            Follow.followee_id == target,
            Follow.status == FollowStatus.ACCEPTED,
        )
        .count()
    )
    members = db_session.query(ListMember).filter(ListMember.list_id == list_id).count()
    assert accepted == 0
    assert members == 0
