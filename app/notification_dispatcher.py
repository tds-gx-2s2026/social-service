"""Manda el outbox de notificaciones a notification-service (spec #65, sección 3).

Toma los pendientes vencidos cuyo follow sigue en pie, completa el handle del
seguidor con identity y los manda por HTTP con la API key interna. Si algo falla,
reintenta con espera creciente y sin tope de intentos: notificaciones deduplica
por `eventId`.
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import tuple_
from sqlalchemy.orm import Session

from app.models import Follow, FollowStatus, NotificationOutbox

log = logging.getLogger(__name__)

BATCH_SIZE = 50
# Espera después de cada intento fallido; desde el cuarto, cada 10 minutos.
BACKOFF_SECONDS = (5, 30, 120, 600)
# Los ya enviados se borran después de una semana.
RETENTION = timedelta(days=7)
SEND_TIMEOUT_SECONDS = 2.0
# Mientras se manda un lote, sus eventos quedan reservados este tiempo: otra
# vuelta no los vuelve a tomar. Alcanza para 50 envíos con su timeout.
LEASE = timedelta(minutes=5)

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
    """Una vuelta del outbox, en tres pasos para no tener filas bloqueadas por la red.

    1. Transacción corta: toma el lote, descarta los follows que ya no existen y
       reserva el resto por `LEASE`.
    2. Sin transacción: pide los handles a identity y manda cada evento.
    3. Transacción corta: guarda el resultado de cada envío y borra los viejos.
    """
    moment = now or datetime.now(UTC)
    claimed, dropped = _claim(db, moment)
    report = {"sent": 0, "retry": 0, "skipped": dropped}

    if claimed:
        try:
            profiles = await resolve_profiles(sorted({str(e.actor_id) for _, e in claimed}))
        except Exception as error:  # identity caído o respuesta inválida
            log.warning("No se pudieron resolver los handles: %s", type(error).__name__)
            for row, event in claimed:
                _schedule_retry(row, event.attempts, moment)
            report["retry"] = len(claimed)
        else:
            for row, event in claimed:
                profile = profiles.get(str(event.actor_id))
                if profile is None:
                    # Identity omite cuentas eliminadas y suspendidas: no se
                    # notifica la acción de alguien que ya no está o fue sancionado.
                    row.sent_at = moment
                    report["skipped"] += 1
                elif await send(_payload(event, profile["username"])):
                    row.sent_at = moment
                    report["sent"] += 1
                else:
                    _schedule_retry(row, event.attempts, moment)
                    report["retry"] += 1

    db.query(NotificationOutbox).filter(NotificationOutbox.sent_at < moment - RETENTION).delete(
        synchronize_session=False
    )
    db.commit()
    return report


@dataclass(frozen=True)
class _Pending:
    """Copia de la fila para usarla sin volver a la base mientras se manda."""

    event_id: uuid.UUID
    event_type: str
    actor_id: uuid.UUID
    recipient_id: uuid.UUID
    occurred_at: datetime
    attempts: int


def _claim(db: Session, moment: datetime) -> tuple[list[tuple[NotificationOutbox, _Pending]], int]:
    # SKIP LOCKED: si algún día hay dos réplicas, no toman el mismo evento a la vez.
    rows = (
        db.query(NotificationOutbox)
        .filter(NotificationOutbox.sent_at.is_(None), NotificationOutbox.next_attempt_at <= moment)
        .order_by(NotificationOutbox.next_attempt_at)
        .limit(BATCH_SIZE)
        .with_for_update(skip_locked=True)
        .all()
    )
    active = _accepted_follows(db, {(row.actor_id, row.recipient_id) for row in rows})
    claimed, dropped = [], 0
    for row in rows:
        if (row.actor_id, row.recipient_id) in active:
            claimed.append((row, _snapshot(row)))
            row.next_attempt_at = moment + LEASE
        else:
            # Dejó de seguir o hubo un bloqueo (que borra los follows) antes del
            # envío: ya no hay nada que avisar.
            row.sent_at = moment
            dropped += 1
    db.commit()
    return claimed, dropped


def _accepted_follows(
    db: Session, pairs: set[tuple[uuid.UUID, uuid.UUID]]
) -> set[tuple[uuid.UUID, uuid.UUID]]:
    if not pairs:
        return set()
    found = (
        db.query(Follow.follower_id, Follow.followee_id)
        .filter(
            tuple_(Follow.follower_id, Follow.followee_id).in_(pairs),
            Follow.status == FollowStatus.ACCEPTED,
        )
        .all()
    )
    return {(follower, followee) for follower, followee in found}


def _snapshot(row: NotificationOutbox) -> _Pending:
    return _Pending(
        event_id=row.event_id,
        event_type=row.event_type,
        actor_id=row.actor_id,
        recipient_id=row.recipient_id,
        occurred_at=row.occurred_at,
        attempts=row.attempts,
    )


def _schedule_retry(row: NotificationOutbox, attempts: int, moment: datetime) -> None:
    row.attempts = attempts + 1
    row.next_attempt_at = moment + next_delay(row.attempts)


def _payload(event: _Pending, actor_username: str) -> dict:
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
