"""Outbox de notificaciones contra PostgreSQL real (H1, udesa-x#45)."""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

from app import auth
from app.models import Follow, FollowStatus, NotificationOutbox
from app.notification_dispatcher import BACKOFF_SECONDS, LEASE, dispatch_batch
from app.notification_outbox import record_follow_accepted
from tests.integration.conftest import TestSessionLocal

KEY_HEADER = {"X-Internal-Api-Key": "test-key"}


def _follow(db_session, follower, followee, now):
    db_session.add(
        Follow(
            follower_id=follower,
            followee_id=followee,
            status=FollowStatus.ACCEPTED,
            accepted_at=now,
        )
    )
    record_follow_accepted(db_session, follower, followee, now=now)


def _outbox(db_session):
    db_session.expire_all()
    return db_session.query(NotificationOutbox).all()


def test_seguir_una_cuenta_publica_guarda_el_evento_con_el_follow(client, db_session):
    follower, followee = str(uuid.uuid4()), str(uuid.uuid4())
    context = auth.AuthenticatedContext(sub=follower, role="USER", sid="s")
    client.app.dependency_overrides[auth.get_current_user] = lambda: context
    try:
        with patch("app.routers.follows.get_user_privacy", return_value=False):
            response = client.post(f"/follows/{followee}")
    finally:
        client.app.dependency_overrides.pop(auth.get_current_user, None)

    assert response.status_code == 201
    [event] = _outbox(db_session)
    assert str(event.actor_id) == follower
    assert str(event.recipient_id) == followee
    assert event.event_type == "social.follow.accepted"


def test_aceptar_pendientes_guarda_un_evento_por_solicitante(client, db_session, monkeypatch):
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "test-key")
    followee = uuid.uuid4()
    requesters = [uuid.uuid4(), uuid.uuid4()]
    db_session.add_all(
        Follow(follower_id=r, followee_id=followee, status=FollowStatus.PENDING) for r in requesters
    )
    db_session.commit()

    client.post(f"/internal/users/{followee}/accept-pending-follows", headers=KEY_HEADER)

    assert sorted(e.actor_id for e in _outbox(db_session)) == sorted(requesters)


def test_aceptar_pendientes_no_emite_por_una_solicitud_ya_aprobada(client, db_session, monkeypatch):
    # Una solicitud que ya aprobó /follow-requests/{id}/approve no vuelve a
    # aceptarse ni genera un segundo evento (review de social-service#27).
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", "test-key")
    followee, pending, approved = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    db_session.add_all(
        [
            Follow(follower_id=pending, followee_id=followee, status=FollowStatus.PENDING),
            Follow(
                follower_id=approved,
                followee_id=followee,
                status=FollowStatus.ACCEPTED,
                accepted_at=datetime.now(UTC),
            ),
        ]
    )
    db_session.commit()

    response = client.post(f"/internal/users/{followee}/accept-pending-follows", headers=KEY_HEADER)

    assert response.json() == {"accepted": 1}
    assert [e.actor_id for e in _outbox(db_session)] == [pending]


async def test_el_envio_marca_los_vencidos_y_deja_los_futuros(db_session):
    now = datetime.now(UTC)
    due, future = uuid.uuid4(), uuid.uuid4()
    _follow(db_session, due, uuid.uuid4(), now - timedelta(seconds=10))
    _follow(db_session, future, uuid.uuid4(), now + timedelta(minutes=5))
    db_session.commit()
    send = AsyncMock(return_value=True)
    profiles = AsyncMock(return_value={str(due): {"username": "@ana"}})

    report = await dispatch_batch(db_session, send, profiles, now=now)

    assert report == {"sent": 1, "retry": 0, "skipped": 0}
    assert send.call_args.args[0]["actorUsername"] == "@ana"
    sent = {e.actor_id: e.sent_at for e in _outbox(db_session)}
    assert sent[due] is not None
    assert sent[future] is None


async def test_los_enviados_hace_mas_de_una_semana_se_borran(db_session):
    now = datetime.now(UTC)
    record_follow_accepted(db_session, uuid.uuid4(), uuid.uuid4(), now=now - timedelta(days=8))
    db_session.commit()
    old = db_session.query(NotificationOutbox).one()
    old.sent_at = now - timedelta(days=8)
    db_session.commit()

    await dispatch_batch(db_session, AsyncMock(), AsyncMock(), now=now)

    assert _outbox(db_session) == []


async def test_mientras_manda_no_quedan_filas_bloqueadas(db_session):
    # Review de social-service#27: la red queda fuera de la transacción.
    now = datetime.now(UTC)
    follower = uuid.uuid4()
    _follow(db_session, follower, uuid.uuid4(), now - timedelta(seconds=10))
    db_session.commit()
    seen = {}

    async def send(payload):
        with TestSessionLocal() as other:
            row = (
                other.query(NotificationOutbox)
                .filter(NotificationOutbox.event_id == payload["eventId"])
                .with_for_update(nowait=True)
                .one()
            )
            seen["next_attempt_at"] = row.next_attempt_at
        return True

    profiles = AsyncMock(return_value={str(follower): {"username": "@ana"}})
    report = await dispatch_batch(db_session, send, profiles, now=now)

    assert report["sent"] == 1
    assert seen["next_attempt_at"] == now + LEASE
    [event] = _outbox(db_session)
    assert event.sent_at is not None


async def test_un_follow_deshecho_antes_del_envio_no_se_notifica(client, db_session):
    now = datetime.now(UTC)
    follower, followee = uuid.uuid4(), uuid.uuid4()
    _follow(db_session, follower, followee, now - timedelta(seconds=10))
    db_session.commit()
    db_session.query(Follow).delete()
    db_session.commit()
    send = AsyncMock(return_value=True)

    report = await dispatch_batch(db_session, send, AsyncMock(), now=now)

    send.assert_not_called()
    assert report == {"sent": 0, "retry": 0, "skipped": 1}
    [event] = _outbox(db_session)
    assert event.sent_at is not None


async def test_un_envio_fallido_queda_para_reintentar(db_session):
    now = datetime.now(UTC)
    follower = uuid.uuid4()
    _follow(db_session, follower, uuid.uuid4(), now - timedelta(seconds=10))
    db_session.commit()
    profiles = AsyncMock(return_value={str(follower): {"username": "@ana"}})

    report = await dispatch_batch(db_session, AsyncMock(return_value=False), profiles, now=now)

    assert report["retry"] == 1
    [event] = _outbox(db_session)
    assert event.sent_at is None
    assert event.attempts == 1
    assert event.next_attempt_at == now + timedelta(seconds=BACKOFF_SECONDS[0])
