import uuid

import pytest

from app.auth import AuthenticatedContext, get_current_user
from app.main import app
from app.models import Block, Follow, FollowStatus, ListMember, Mute, UserList


@pytest.fixture
def viewer():
    id_ = uuid.uuid4()
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedContext(
        sub=str(id_), role="USER", sid="test"
    )
    yield id_
    app.dependency_overrides.pop(get_current_user, None)


def make_list(db, owner, members):
    lst = UserList(owner_id=owner, name="L")
    db.add(lst)
    db.flush()
    db.add_all([ListMember(list_id=lst.id, member_id=m) for m in members])
    db.commit()
    return lst.id


def get_feed(client, list_id):
    return client.get(
        f"/internal/lists/{list_id}/feed-authors", headers={"Authorization": "Bearer test"}
    )


def test_miembros_seguidos_aceptados_salen_ordenados(client, db_session, viewer):
    members = [uuid.uuid4() for _ in range(3)]
    db_session.add_all(
        [Follow(follower_id=viewer, followee_id=m, status=FollowStatus.ACCEPTED) for m in members]
    )
    list_id = make_list(db_session, viewer, members)

    r = get_feed(client, list_id)

    assert r.status_code == 200
    assert r.json() == {"authorIds": sorted(str(m) for m in members), "mutedAuthorIds": []}


def test_miembro_sin_follow_o_pendiente_queda_fuera(client, db_session, viewer):
    ok, nofollow, pending = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    db_session.add_all(
        [
            Follow(follower_id=viewer, followee_id=ok, status=FollowStatus.ACCEPTED),
            Follow(follower_id=viewer, followee_id=pending, status=FollowStatus.PENDING),
        ]
    )
    list_id = make_list(db_session, viewer, [ok, nofollow, pending])

    assert get_feed(client, list_id).json()["authorIds"] == [str(ok)]


def test_block_en_cualquier_direccion_excluye(client, db_session, viewer):
    ok, blocked_by_me, blocked_me = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    db_session.add_all(
        [
            Follow(follower_id=viewer, followee_id=m, status=FollowStatus.ACCEPTED)
            for m in (ok, blocked_by_me, blocked_me)
        ]
        + [
            Block(blocker_id=viewer, blocked_id=blocked_by_me),
            Block(blocker_id=blocked_me, blocked_id=viewer),
        ]
    )
    list_id = make_list(db_session, viewer, [ok, blocked_by_me, blocked_me])

    r = get_feed(client, list_id)

    assert r.json() == {"authorIds": [str(ok)], "mutedAuthorIds": []}


def test_silenciados_del_viewer_van_a_muted_y_no_a_authors(client, db_session, viewer):
    # mutedAuthorIds trae TODOS los silenciados del viewer (no solo miembros): post-service
    # lo usa tambien para descartar reposts de originales silenciados, igual que «Siguiendo».
    ok, muted, muted_non_member = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    other_muter, muted_by_other = uuid.uuid4(), uuid.uuid4()
    db_session.add_all(
        [
            Follow(follower_id=viewer, followee_id=m, status=FollowStatus.ACCEPTED)
            for m in (ok, muted)
        ]
        + [
            Mute(muter_id=viewer, muted_id=muted),
            Mute(muter_id=viewer, muted_id=muted_non_member),
            Mute(muter_id=other_muter, muted_id=muted_by_other),
            Mute(muter_id=other_muter, muted_id=ok),
        ]
    )
    list_id = make_list(db_session, viewer, [ok, muted])

    r = get_feed(client, list_id)

    assert r.json() == {
        "authorIds": [str(ok)],
        "mutedAuthorIds": sorted([str(muted), str(muted_non_member)]),
    }


def test_lista_ajena_o_inexistente_404(client, db_session, viewer):
    other_list = make_list(db_session, uuid.uuid4(), [])

    for list_id in (other_list, uuid.uuid4()):
        r = get_feed(client, list_id)
        assert r.status_code == 404
        assert r.json() == {"detail": "List not found"}


def test_sin_bearer_401(client):
    assert client.get(f"/internal/lists/{uuid.uuid4()}/feed-authors").status_code == 401
