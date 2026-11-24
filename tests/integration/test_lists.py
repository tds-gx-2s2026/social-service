import threading
import time
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.auth import AuthenticatedContext, get_current_user
from app.main import app
from app.models import Follow, FollowStatus, UserList
from app.routers import lists as lists_router


@pytest.fixture
def actor():
    id_ = uuid.uuid4()
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedContext(
        sub=str(id_), role="USER", sid="test"
    )
    yield id_
    app.dependency_overrides.pop(get_current_user, None)


def test_create_and_list_own_lists(client, actor):
    r = client.post("/lists", json={"name": "  Compañeros  "})
    assert r.status_code == 201 and r.json()["name"] == "Compañeros"
    assert r.json()["memberCount"] == 0
    assert [i["name"] for i in client.get("/lists").json()["items"]] == ["Compañeros"]


def test_name_taken_ignores_case_and_spaces(client, actor):
    client.post("/lists", json={"name": "Amigos"})
    r = client.post("/lists", json={"name": " amigos "})
    assert r.status_code == 409 and r.json()["detail"] == "LIST_NAME_TAKEN"


def test_rename_to_own_name_with_other_case_is_ok(client, actor):
    list_id = client.post("/lists", json={"name": "Amigos"}).json()["id"]
    r = client.patch(f"/lists/{list_id}", json={"name": "AMIGOS"})
    assert r.status_code == 200 and r.json()["name"] == "AMIGOS"


def test_rename_updates_updated_at(client, db_session, actor):
    list_id = client.post("/lists", json={"name": "Amigos"}).json()["id"]
    before = db_session.get(UserList, uuid.UUID(list_id)).updated_at
    client.patch(f"/lists/{list_id}", json={"name": "Otros"})
    db_session.expire_all()
    assert db_session.get(UserList, uuid.UUID(list_id)).updated_at > before


def test_rename_to_other_list_name_conflicts(client, actor):
    client.post("/lists", json={"name": "Amigos"})
    other = client.post("/lists", json={"name": "Trabajo"}).json()["id"]
    r = client.patch(f"/lists/{other}", json={"name": "amigos"})
    assert r.status_code == 409 and r.json()["detail"] == "LIST_NAME_TAKEN"


def test_name_validation(client, actor):
    for bad in ["", "   ", "x" * 26]:
        assert client.post("/lists", json={"name": bad}).status_code == 422
    assert client.post("/lists", json={"name": "x" * 25}).status_code == 201


def test_list_limit(client, actor):
    for i in range(20):
        assert client.post("/lists", json={"name": f"l{i}"}).status_code == 201
    r = client.post("/lists", json={"name": "l20"})
    assert r.status_code == 409 and r.json()["detail"] == "LIST_LIMIT_REACHED"


def test_other_users_list_is_404_everywhere(client, actor, db_session):
    foreign = UserList(owner_id=uuid.uuid4(), name="Ajena")
    db_session.add(foreign)
    db_session.commit()
    assert client.patch(f"/lists/{foreign.id}", json={"name": "X"}).status_code == 404
    assert client.delete(f"/lists/{foreign.id}").status_code == 404
    assert client.get("/lists").json()["items"] == []
    assert client.delete(f"/lists/{uuid.uuid4()}").status_code == 404


def test_delete_list_keeps_follows(client, actor, db_session):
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
    list_id = client.post("/lists", json={"name": "Amigos"}).json()["id"]
    assert client.delete(f"/lists/{list_id}").status_code == 204
    assert client.get("/lists").json()["items"] == []
    assert db_session.query(Follow).count() == 1


def test_lists_ordered_newest_first(client, actor):
    for name in ["a", "b", "c"]:
        client.post("/lists", json={"name": name})
    assert [i["name"] for i in client.get("/lists").json()["items"]] == ["c", "b", "a"]


def test_concurrent_creates_do_not_exceed_limit(
    client, actor, session_factory, db_session, monkeypatch
):
    original = lists_router._name_taken

    def slow_name_taken(*args, **kwargs):
        # Widen the window between the limit check and the insert: without the
        # advisory lock both requests would see 19 lists and both would insert.
        result = original(*args, **kwargs)
        time.sleep(0.3)
        return result

    monkeypatch.setattr(lists_router, "_name_taken", slow_name_taken)
    for i in range(19):
        assert client.post("/lists", json={"name": f"l{i}"}).status_code == 201
    barrier = threading.Barrier(2)
    codes = []

    def post(name):
        c = TestClient(app)
        barrier.wait()
        codes.append(c.post("/lists", json={"name": name}).status_code)

    threads = [threading.Thread(target=post, args=(n,)) for n in ("x1", "x2")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(codes) == [201, 409]
    check = session_factory()
    try:
        assert check.query(UserList).filter(UserList.owner_id == actor).count() == 20
    finally:
        check.close()
