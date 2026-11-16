import uuid

import pytest

from app import auth
from app.models import Block, Follow, FollowStatus

KEY_HEADER = {"X-Internal-Api-Key": "test-key"}


@pytest.fixture(autouse=True)
def _internal_key(monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "test-key")


def _get(client, a, b, headers=KEY_HEADER):
    return client.get(f"/internal/users/{a}/relationship/{b}", headers=headers)


def test_follow_aceptado_en_ambos_sentidos_es_mutuo(client, db_session):
    a, b = uuid.uuid4(), uuid.uuid4()
    db_session.add_all(
        [
            Follow(follower_id=a, followee_id=b, status=FollowStatus.ACCEPTED),
            Follow(follower_id=b, followee_id=a, status=FollowStatus.ACCEPTED),
        ]
    )
    db_session.commit()

    assert _get(client, a, b).json() == {"mutualFollow": True, "blocked": False}
    assert _get(client, b, a).json() == {"mutualFollow": True, "blocked": False}


@pytest.mark.parametrize("vuelta", [None, FollowStatus.PENDING])
def test_un_solo_sentido_o_una_solicitud_pendiente_no_es_mutuo(client, db_session, vuelta):
    a, b = uuid.uuid4(), uuid.uuid4()
    db_session.add(Follow(follower_id=a, followee_id=b, status=FollowStatus.ACCEPTED))
    if vuelta is not None:
        db_session.add(Follow(follower_id=b, followee_id=a, status=vuelta))
    db_session.commit()

    assert _get(client, a, b).json() == {"mutualFollow": False, "blocked": False}


def test_no_cuenta_follows_de_otros_pares(client, db_session):
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    db_session.add_all(
        [
            Follow(follower_id=a, followee_id=b, status=FollowStatus.ACCEPTED),
            Follow(follower_id=c, followee_id=a, status=FollowStatus.ACCEPTED),
        ]
    )
    db_session.commit()

    assert _get(client, a, b).json()["mutualFollow"] is False


@pytest.mark.parametrize("quien_bloquea", ["a", "b"])
def test_un_bloqueo_en_cualquier_sentido_se_informa(client, db_session, quien_bloquea):
    a, b = uuid.uuid4(), uuid.uuid4()
    blocker, blocked = (a, b) if quien_bloquea == "a" else (b, a)
    db_session.add(Block(blocker_id=blocker, blocked_id=blocked))
    db_session.commit()

    assert _get(client, a, b).json() == {"mutualFollow": False, "blocked": True}


def test_un_bloqueo_con_terceros_no_afecta_al_par(client, db_session):
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    db_session.add(Block(blocker_id=a, blocked_id=c))
    db_session.commit()

    assert _get(client, a, b).json()["blocked"] is False


def test_requiere_api_key_interna(client):
    assert _get(client, uuid.uuid4(), uuid.uuid4(), headers={}).status_code == 401


def test_rechaza_ids_que_no_son_uuid(client):
    assert _get(client, "no-es-uuid", uuid.uuid4()).status_code == 422


def test_rejects_wrong_internal_key(client):
    assert (
        _get(
            client, uuid.uuid4(), uuid.uuid4(), headers={"X-Internal-Api-Key": "wrong"}
        ).status_code
        == 401
    )


def test_unconfigured_internal_key_fails_closed(client, monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "")
    assert _get(client, uuid.uuid4(), uuid.uuid4()).status_code == 503
