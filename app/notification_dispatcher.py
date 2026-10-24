"""Manda el outbox de notificaciones a notification-service (spec #65, sección 3).

Toma los pendientes vencidos, completa el handle del seguidor con identity y los
manda por HTTP con la API key interna. Si algo falla, reintenta con espera
creciente y sin tope de intentos: notificaciones deduplica por `eventId`.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy.orm import Session

from app.models import NotificationOutbox

log = logging.getLogger(__name__)

BATCH_SIZE = 50
# Espera después de cada intento fallido; desde el cuarto, cada 10 minutos.
BACKOFF_SECONDS = (5, 30, 120, 600)
# Los ya enviados se borran después de una semana.
RETENTION = timedelta(days=7)
SEND_TIMEOUT_SECONDS = 2.0

Sender = Callable[[dict], Awaitable[bool]]
ProfileResolver = Callable[[list[str]], Awaitable[dict[str, dict]]]


def is_enabled(notification_service_url: str, internal_api_key: str) -> bool:
    """Sin destino o sin credencial el proceso no arranca y los eventos esperan."""
    return bool(notification_service_url and internal_api_key)


def next_delay(attempts: int) -> timedelta:
    index = min(attempts, len(BACKOFF_SECONDS)) - 1
    return timedelta(seconds=BACKOFF_SECONDS[index])


def http_sender(
    base_url: str, internal_api_key: str, transport: httpx.AsyncBaseTransport | None = None
) -> Sender:
    url = f"{base_url.rstrip('/')}/internal/events"

    async def send(payload: dict) -> bool:
        try:
            async with httpx.AsyncClient(
                timeout=SEND_TIMEOUT_SECONDS, transport=transport
            ) as client:
                response = await client.post(
                    url, json=payload, headers={"X-Internal-Api-Key": internal_api_key}
                )
        except httpx.RequestError as error:
            log.warning("notification-service no responde: %s", type(error).__name__)
            return False
        if not response.is_success:
            log.warning("notification-service rechazó el evento: status %s", response.status_code)
        return response.is_success

    return send


async def dispatch_batch(
    db: Session, send: Sender, resolve_profiles: ProfileResolver, now: datetime | None = None
) -> dict[str, int]:
    moment = now or datetime.now(UTC)
    report = {"sent": 0, "retry": 0, "skipped": 0}

    # SKIP LOCKED: si algún día hay dos réplicas, no mandan el mismo evento a la vez.
    pending = (
        db.query(NotificationOutbox)
        .filter(NotificationOutbox.sent_at.is_(None), NotificationOutbox.next_attempt_at <= moment)
        .order_by(NotificationOutbox.next_attempt_at)
        .limit(BATCH_SIZE)
        .with_for_update(skip_locked=True)
        .all()
    )

    if pending:
        try:
            profiles = await resolve_profiles(sorted({str(event.actor_id) for event in pending}))
        except Exception as error:  # identity caído o respuesta inválida
            log.warning("No se pudieron resolver los handles: %s", type(error).__name__)
            for event in pending:
                _schedule_retry(event, moment)
            report["retry"] = len(pending)
        else:
            for event in pending:
                profile = profiles.get(str(event.actor_id))
                if profile is None:
                    # Identity omite cuentas eliminadas y suspendidas: no se
                    # notifica la acción de alguien que ya no está o fue sancionado.
                    event.sent_at = moment
                    report["skipped"] += 1
                elif await send(_payload(event, profile["username"])):
                    event.sent_at = moment
                    report["sent"] += 1
                else:
                    _schedule_retry(event, moment)
                    report["retry"] += 1

    db.query(NotificationOutbox).filter(NotificationOutbox.sent_at < moment - RETENTION).delete(
        synchronize_session=False
    )
    db.commit()
    return report


def _schedule_retry(event: NotificationOutbox, moment: datetime) -> None:
    event.attempts += 1
    event.next_attempt_at = moment + next_delay(event.attempts)


def _payload(event: NotificationOutbox, actor_username: str) -> dict:
    return {
        "eventId": str(event.event_id),
        "type": event.event_type,
        "occurredAt": event.occurred_at.isoformat(),
        "actorId": str(event.actor_id),
        "actorUsername": actor_username,
        "recipientId": str(event.recipient_id),
        "target": {"type": "PROFILE", "id": str(event.actor_id)},
    }


async def run_forever(
    session_factory: Callable[[], Session],
    send: Sender,
    resolve_profiles: ProfileResolver,
    interval_seconds: float,
) -> None:  # pragma: no cover - el bucle sólo llama a dispatch_batch, testeado aparte
    while True:
        db = session_factory()
        try:
            await dispatch_batch(db, send, resolve_profiles)
        except Exception:
            log.exception("Falló una vuelta del outbox de notificaciones")
            db.rollback()
        finally:
            db.close()
        await asyncio.sleep(interval_seconds)
