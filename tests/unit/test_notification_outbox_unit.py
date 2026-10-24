import uuid
from datetime import UTC, datetime
from unittest.mock import MagicMock

from app.models import NotificationOutbox
from app.notification_outbox import FOLLOW_ACCEPTED, record_follow_accepted


def test_registra_el_evento_de_nuevo_seguidor_pendiente_de_envio():
    db = MagicMock()
    follower, followee = uuid.uuid4(), uuid.uuid4()
    now = datetime(2026, 10, 24, 12, 0, tzinfo=UTC)

    record_follow_accepted(db, follower, str(followee), now=now)

    event = db.add.call_args.args[0]
    assert isinstance(event, NotificationOutbox)
    assert isinstance(event.event_id, uuid.UUID)
    assert event.event_type == FOLLOW_ACCEPTED == "social.follow.accepted"
    assert event.actor_id == follower
    # Acepta el id como str (viene del token) y lo guarda como UUID.
    assert event.recipient_id == followee
    assert event.occurred_at == now
    assert event.next_attempt_at == now
    assert event.attempts == 0
    assert event.sent_at is None


def test_cada_evento_tiene_su_propio_id_para_deduplicar():
    db = MagicMock()
    actor, recipient = uuid.uuid4(), uuid.uuid4()

    record_follow_accepted(db, actor, recipient)
    record_follow_accepted(db, actor, recipient)

    first, second = (call.args[0] for call in db.add.call_args_list)
    assert first.event_id != second.event_id
