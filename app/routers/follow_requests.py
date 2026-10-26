"""Solicitudes de seguimiento recibidas por una cuenta privada (#242).

POST /follows deja la relacion PENDING cuando el destino es privado. Este router
es la vista del destinatario: listarlas, aprobarlas y rechazarlas. El actor sale
siempre del token; ninguna ruta acepta el id del destinatario.
"""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, delete, or_, update
from sqlalchemy.orm import Session

from app.auth import AuthenticatedContext, get_current_user
from app.cursors import decode_cursor
from app.database import get_db
from app.follow_counts import follow_counts
from app.hydrated_pages import Keyset, fill_hydrated_page
from app.identity_profiles import get_profiles_batch
from app.models import Follow, FollowStatus
from app.notification_outbox import record_follow_accepted
from app.pair_locks import lock_user_pair, pair_is_blocked
from app.schemas import (
    FollowRequestApproveResponse,
    FollowRequestItem,
    FollowRequestListResponse,
    FollowRequestRejectResponse,
)

router = APIRouter(prefix="/follow-requests", tags=["follow-requests"])

MAX_FILL_ROUNDS = 5
# Un solo texto para todo caso negativo: no revela si la solicitud nunca
# existio, se cancelo, la borro un bloqueo o una baja de cuenta.
NOT_FOUND = "Follow request not found"


def _pending_page_query(db: Session, followee_id: UUID, after: Keyset | None, limit: int):
    query = db.query(Follow).filter(
        Follow.followee_id == followee_id, Follow.status == FollowStatus.PENDING
    )
    if after is not None:
        after_time, after_id = after
        query = query.filter(
            or_(
                Follow.created_at < after_time,
                and_(Follow.created_at == after_time, Follow.id < after_id),
            )
        )
    return query.order_by(Follow.created_at.desc(), Follow.id.desc()).limit(limit)


@router.get("", response_model=FollowRequestListResponse)
async def list_follow_requests(
    cursor: str | None = None,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FollowRequestListResponse:
    """Pendientes que recibio el actor, de la mas reciente a la mas vieja.

    Quien Identity omite (cuenta eliminada o suspendida) no se lista: la pagina
    se completa con la siguiente, igual que GET /blocks.
    """
    followee_id = UUID(current_user.sub)
    entries, next_cursor = await fill_hydrated_page(
        fetch_rows=lambda after, limit: _pending_page_query(db, followee_id, after, limit).all(),
        profile_id=lambda row: row.follower_id,
        keyset=lambda row: (row.created_at, row.id),
        fetch_profiles=get_profiles_batch,
        after=decode_cursor(cursor),
        max_passes=MAX_FILL_ROUNDS,
    )
    return FollowRequestListResponse(
        items=[
            FollowRequestItem(
                id=row.follower_id,
                username=profile["username"],
                displayName=profile["displayName"],
                avatarUrl=profile.get("avatarUrl"),
                requestedAt=row.created_at,
            )
            for row, profile in entries
        ],
        nextCursor=next_cursor,
    )


def _pair_filter(requester_id: UUID, followee_id: UUID):
    return and_(Follow.follower_id == requester_id, Follow.followee_id == followee_id)


@router.post("/{requester_id}/approve", response_model=FollowRequestApproveResponse)
async def approve_follow_request(
    requester_id: UUID,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FollowRequestApproveResponse:
    """PENDING -> ACCEPTED de forma atomica. Repetirlo sobre ACCEPTED devuelve 200.

    No consulta a Identity: si el solicitante elimino la cuenta y
    el aviso todavia no llego, la fila puede quedar ACCEPTED hasta que el aviso
    la borre en cualquier estado (ADR 0005).
    """
    followee_id = UUID(current_user.sub)

    # Mismo lock que POST /follows y POST /blocks: un bloqueo en vuelo para este
    # par espera a que la aprobacion confirme y despues borra el follow, en vez
    # de cruzarse y dejar bloqueo y follow vivos a la vez.
    lock_user_pair(db, requester_id, followee_id)
    if pair_is_blocked(db, requester_id, followee_id):
        raise HTTPException(status_code=404, detail=NOT_FOUND)

    # El UPDATE condicional decide las carreras con cancelar, rechazar u otra
    # aprobacion: solo una transaccion encuentra la fila todavia PENDING.
    approved = db.execute(
        update(Follow)
        .where(_pair_filter(requester_id, followee_id), Follow.status == FollowStatus.PENDING)
        .values(status=FollowStatus.ACCEPTED, accepted_at=datetime.now(UTC))
    ).rowcount
    if approved == 1:
        # Sólo la transacción que aceptó la fila emite el evento: reaprobar no lo repite.
        record_follow_accepted(db, requester_id, followee_id)
    if approved == 0:
        already_accepted = (
            db.query(Follow.id)
            .filter(_pair_filter(requester_id, followee_id), Follow.status == FollowStatus.ACCEPTED)
            .first()
        )
        if already_accepted is None:
            raise HTTPException(status_code=404, detail=NOT_FOUND)

    db.commit()
    counts = follow_counts(db, followee_id)
    return FollowRequestApproveResponse(followersCount=counts.followers)


@router.delete("/{requester_id}", response_model=FollowRequestRejectResponse)
async def reject_follow_request(
    requester_id: UUID,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FollowRequestRejectResponse:
    """Borra la solicitud PENDING. Nunca toca un follow ACCEPTED.

    Sacar a un seguidor ya aceptado es otra operacion, fuera de #242. Si la
    cuenta paso a publica con la lista abierta, rechazar responde 404 y el
    seguidor queda.
    """
    followee_id = UUID(current_user.sub)

    lock_user_pair(db, requester_id, followee_id)
    rejected = db.execute(
        delete(Follow).where(
            _pair_filter(requester_id, followee_id), Follow.status == FollowStatus.PENDING
        )
    ).rowcount
    if rejected == 0:
        raise HTTPException(status_code=404, detail=NOT_FOUND)

    db.commit()
    return FollowRequestRejectResponse()
