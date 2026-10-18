"""Solicitudes de seguimiento recibidas por una cuenta privada (#242).

POST /follows deja la relacion PENDING cuando el destino es privado. Este router
es la vista del destinatario: listarlas, aprobarlas y rechazarlas. El actor sale
siempre del token; ninguna ruta acepta el id del destinatario.
"""

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.auth import AuthenticatedContext, get_current_user
from app.cursors import decode_cursor
from app.database import get_db
from app.hydrated_pages import Keyset, fill_hydrated_page
from app.identity_profiles import get_profiles_batch
from app.models import Follow, FollowStatus
from app.schemas import FollowRequestItem, FollowRequestListResponse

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
