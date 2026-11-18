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


def _rel(*, mutual=False, blocked=False, a_follows_b=False, b_follows_a=False):
    return {
        "mutualFollow": mutual,
        "blocked": blocked,
        "aFollowsB": a_follows_b,
        "bFollowsA": b_follows_a,
    }


def test_sin_relacion_todo_es_falso(client, db_session):
    assert _get(client, uuid.uuid4(), uuid.uuid4()).json() == _rel()


def test_follow_aceptado_en_ambos_sentidos_es_mutuo(client, db_session):
    a, b = uuid.uuid4(), uuid.uuid4()
    db_session.add_all(
        [
            Follow(follower_id=a, followee_id=b, status=FollowStatus.ACCEPTED),
            Follow(follower_id=b, followee_id=a, status=FollowStatus.ACCEPTED),
        ]
    )
    db_session.commit()

    both = _rel(mutual=True, a_follows_b=True, b_follows_a=True)
    assert _get(client, a, b).json() == both
    assert _get(client, b, a).json() == both


def test_un_follow_de_un_solo_sentido_se_informa_en_cada_direccion(client, db_session):
    a, b = uuid.uuid4(), uuid.uuid4()
    db_session.add(Follow(follower_id=b, followee_id=a, status=FollowStatus.ACCEPTED))
    db_session.commit()

    # El caso de post-service (udesa-x#108): autor a, mencionado b que lo sigue.
    assert _get(client, a, b).json() == _rel(b_follows_a=True)
    assert _get(client, b, a).json() == _rel(a_follows_b=True)


@pytest.mark.parametrize("vuelta", [None, FollowStatus.PENDING])
def test_un_solo_sentido_o_una_solicitud_pendiente_no_es_mutuo(client, db_session, vuelta):
    a, b = uuid.uuid4(), uuid.uuid4()
    db_session.add(Follow(follower_id=a, followee_id=b, status=FollowStatus.ACCEPTED))
    if vuelta is not None:
        db_session.add(Follow(follower_id=b, followee_id=a, status=vuelta))
    db_session.commit()

    assert _get(client, a, b).json() == _rel(a_follows_b=True)


def test_una_solicitud_pendiente_no_cuenta_como_follow(client, db_session):
    a, b = uuid.uuid4(), uuid.uuid4()
    db_session.add(Follow(follower_id=b, followee_id=a, status=FollowStatus.PENDING))
    db_session.commit()

    assert _get(client, a, b).json() == _rel()


def test_no_cuenta_follows_de_otros_pares(client, db_session):
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    db_session.add_all(
        [
            Follow(follower_id=a, followee_id=b, status=FollowStatus.ACCEPTED),
            Follow(follower_id=c, followee_id=a, status=FollowStatus.ACCEPTED),
        ]
    )
    db_session.commit()

    body = _get(client, a, b).json()
    assert body["mutualFollow"] is False
    assert body["bFollowsA"] is False


@pytest.mark.parametrize("quien_bloquea", ["a", "b"])
def test_un_bloqueo_en_cualquier_sentido_se_informa(client, db_session, quien_bloquea):
    a, b = uuid.uuid4(), uuid.uuid4()
    blocker, blocked = (a, b) if quien_bloquea == "a" else (b, a)
    db_session.add(Block(blocker_id=blocker, blocked_id=blocked))
    db_session.commit()

    assert _get(client, a, b).json() == _rel(blocked=True)


@pytest.mark.parametrize("quien_bloquea", ["a", "b"])
def test_un_bloqueo_se_informa_junto_con_los_follows(client, db_session, quien_bloquea):
    # Social no oculta el follow detrás del bloqueo: informa los dos y el que
    # consume decide (para messaging y post, el bloqueo gana).
    a, b = uuid.uuid4(), uuid.uuid4()
    blocker, blocked = (a, b) if quien_bloquea == "a" else (b, a)
    db_session.add_all(
        [
            Follow(follower_id=b, followee_id=a, status=FollowStatus.ACCEPTED),
            Block(blocker_id=blocker, blocked_id=blocked),
        ]
    )
    db_session.commit()

    assert _get(client, a, b).json() == _rel(blocked=True, b_follows_a=True)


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
