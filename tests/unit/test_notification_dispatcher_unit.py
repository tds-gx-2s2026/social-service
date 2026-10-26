"""Envío del outbox a notification-service (spec #65, sección 3)."""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app import notification_dispatcher as dispatcher
from app.models import NotificationOutbox

NOW = datetime(2026, 10, 24, 12, 0, tzinfo=UTC)


def _event(actor=None, attempts=0):
    return NotificationOutbox(
        event_id=uuid.uuid4(),
        event_type="social.follow.accepted",
        actor_id=actor or uuid.uuid4(),
        recipient_id=uuid.uuid4(),
        occurred_at=NOW - timedelta(seconds=3),
        attempts=attempts,
        next_attempt_at=NOW,
        sent_at=None,
    )


def _db_with(pending, unfollowed=()):
    """Sesión falsa: `pending` son los vencidos; sus follows siguen en pie salvo `unfollowed`."""
    db = MagicMock()
    query = db.query.return_value.filter.return_value
    query.order_by.return_value.limit.return_value.with_for_update.return_value.all.return_value = (
        pending
    )
    query.all.return_value = [(e.actor_id, e.recipient_id) for e in pending if e not in unfollowed]
    return db


def _profiles_for(*events):
    return AsyncMock(
        return_value={str(e.actor_id): {"username": f"@u{i}"} for i, e in enumerate(events)}
    )


async def test_manda_cada_pendiente_con_el_handle_del_seguidor_y_lo_marca_enviado():
    event = _event()
    db = _db_with([event])
    send = AsyncMock(return_value=True)

    report = await dispatcher.dispatch_batch(db, send, _profiles_for(event), now=NOW)

    payload = send.call_args.args[0]
    assert payload == {
        "eventId": str(event.event_id),
        "type": "social.follow.accepted",
        "occurredAt": event.occurred_at.isoformat(),
        "actorId": str(event.actor_id),
        "actorUsername": "@u0",
        "recipientId": str(event.recipient_id),
        "target": {"type": "PROFILE", "id": str(event.actor_id)},
    }
    assert event.sent_at == NOW
    assert report == {"sent": 1, "retry": 0, "skipped": 0}
    # Una transacción para tomar el lote y otra para guardar el resultado.
    assert db.commit.call_count == 2


async def test_el_lote_se_confirma_antes_de_mandar_y_queda_reservado():
    # Review de social-service#27: no se mantiene el FOR UPDATE durante la red.
    event = _event()
    db = _db_with([event])
    seen = {}

    async def send(payload):
        seen["commits"] = db.commit.call_count
        seen["next_attempt_at"] = event.next_attempt_at
        return True

    await dispatcher.dispatch_batch(db, send, _profiles_for(event), now=NOW)

    assert seen == {"commits": 1, "next_attempt_at": NOW + dispatcher.LEASE}


async def test_si_ya_no_lo_sigue_descarta_el_evento_sin_pedir_handles():
    # Review de social-service#27: dejar de seguir o bloquear antes del envío.
    kept, unfollowed = _event(), _event()
    db = _db_with([kept, unfollowed], unfollowed=[unfollowed])
    send = AsyncMock(return_value=True)
    profiles = _profiles_for(kept)

    report = await dispatcher.dispatch_batch(db, send, profiles, now=NOW)

    profiles.assert_awaited_once_with([str(kept.actor_id)])
    assert [call.args[0]["eventId"] for call in send.call_args_list] == [str(kept.event_id)]
    assert unfollowed.sent_at == NOW
    assert report == {"sent": 1, "retry": 0, "skipped": 1}


async def test_si_notificaciones_falla_reintenta_mas_tarde_con_espera_creciente():
    event = _event(attempts=1)
    db = _db_with([event])

    report = await dispatcher.dispatch_batch(
        db, AsyncMock(return_value=False), _profiles_for(event), now=NOW
    )

    assert event.sent_at is None
    assert event.attempts == 2
    assert event.next_attempt_at == NOW + timedelta(seconds=dispatcher.BACKOFF_SECONDS[1])
    assert report == {"sent": 0, "retry": 1, "skipped": 0}


def test_la_espera_crece_y_despues_queda_fija_sin_tope_de_intentos():
    delays = [dispatcher.next_delay(attempts) for attempts in range(1, 8)]

    assert delays[:4] == [timedelta(seconds=s) for s in dispatcher.BACKOFF_SECONDS]
    assert set(delays[4:]) == {timedelta(seconds=dispatcher.BACKOFF_SECONDS[-1])}


async def test_si_identity_no_responde_reintenta_todo_el_lote_sin_mandar_nada():
    events = [_event(), _event()]
    db = _db_with(events)
    send = AsyncMock(return_value=True)

    report = await dispatcher.dispatch_batch(
        db, send, AsyncMock(side_effect=RuntimeError("identity caído")), now=NOW
    )

    send.assert_not_called()
    assert all(event.attempts == 1 and event.sent_at is None for event in events)
    assert report == {"sent": 0, "retry": 2, "skipped": 0}


async def test_si_el_seguidor_ya_no_existe_descarta_el_evento():
    event = _event()
    db = _db_with([event])
    send = AsyncMock(return_value=True)

    report = await dispatcher.dispatch_batch(db, send, AsyncMock(return_value={}), now=NOW)

    send.assert_not_called()
    assert event.sent_at == NOW
    assert report == {"sent": 0, "retry": 0, "skipped": 1}


async def test_sin_pendientes_no_consulta_a_identity_pero_limpia_los_viejos():
    db = _db_with([])
    profiles = AsyncMock()

    report = await dispatcher.dispatch_batch(db, AsyncMock(), profiles, now=NOW)

    profiles.assert_not_called()
    db.query.return_value.filter.return_value.delete.assert_called_once()
    assert report == {"sent": 0, "retry": 0, "skipped": 0}


class _Transport(httpx.AsyncBaseTransport):
    def __init__(self, status_code=202, error=None):
        self.status_code = status_code
        self.error = error
        self.requests = []

    async def handle_async_request(self, request):
        self.requests.append(request)
        if self.error:
            raise self.error
        return httpx.Response(self.status_code)


@pytest.mark.parametrize(
    ("status_code", "expected"), [(202, True), (200, True), (500, False), (401, False)]
)
async def test_send_event_postea_con_la_api_key_y_solo_un_2xx_es_exito(status_code, expected):
    transport = _Transport(status_code)
    send = dispatcher.http_sender("http://notification:8000/", "clave", transport=transport)

    assert await send({"eventId": "e1"}) is expected
    request = transport.requests[0]
    assert str(request.url) == "http://notification:8000/internal/events"
    assert request.headers["X-Internal-Api-Key"] == "clave"


async def test_send_event_una_falla_de_red_es_un_reintento():
    transport = _Transport(error=httpx.ConnectError("caído"))
    send = dispatcher.http_sender("http://notification:8000", "clave", transport=transport)

    assert await send({"eventId": "e1"}) is False


def test_el_proceso_solo_arranca_con_url_y_api_key():
    assert dispatcher.is_enabled("http://notification:8000", "clave")
    assert not dispatcher.is_enabled("", "clave")
    assert not dispatcher.is_enabled("http://notification:8000", "")
