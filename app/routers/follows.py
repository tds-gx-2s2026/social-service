from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import AuthenticatedContext, get_current_user, get_user_privacy
from app.database import get_db
from app.follow_counts import follow_pair_counts
from app.lists_policy import remove_from_owner_lists
from app.models import Follow, FollowRequestLog, FollowStatus
from app.notification_outbox import record_follow_accepted
from app.pair_locks import lock_user_pair
from app.pair_locks import pair_is_blocked as _pair_is_blocked
from app.schemas import FollowResponse, UnfollowResponse

router = APIRouter(prefix="/follows", tags=["follows"])

RATE_LIMIT_MAX_REQUESTS = 50
RATE_LIMIT_WINDOW = timedelta(hours=1)


@router.post("/{user_id}", response_model=FollowResponse, status_code=201)
async def create_follow(
    user_id: str,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    follower_id = current_user.sub

    if follower_id == user_id:
        raise HTTPException(status_code=400, detail="Cannot follow yourself")

    # Un bloqueo en cualquier direccion hace al otro usuario indistinguible de
    # uno inexistente (CA.4). Va antes del lookup de follow para no filtrar por
    # timing si la relacion existia de antes.
    if _pair_is_blocked(db, follower_id, user_id):
        raise HTTPException(status_code=404, detail="User not found")

    existing = (
        db.query(Follow)
        .filter(Follow.follower_id == follower_id, Follow.followee_id == user_id)
        .first()
    )
    if existing is not None:
        return existing

    window_start = datetime.now(UTC) - RATE_LIMIT_WINDOW
    recent_requests = (
        db.query(FollowRequestLog)
        .filter(
            FollowRequestLog.follower_id == follower_id,
            FollowRequestLog.created_at > window_start,
        )
        .count()
    )
    if recent_requests >= RATE_LIMIT_MAX_REQUESTS:
        raise HTTPException(
            status_code=429,
            detail="Too many follow requests, try again later",
        )

    is_private = await get_user_privacy(user_id)
    status = FollowStatus.PENDING if is_private else FollowStatus.ACCEPTED

    follow = Follow(
        follower_id=follower_id,
        followee_id=user_id,
        status=status,
    )
    if status == FollowStatus.ACCEPTED:
        follow.accepted_at = datetime.now(UTC)

    # get_user_privacy es una ida y vuelta HTTP a identity con la transaccion ya
    # abierta: bajo READ COMMITTED un bloqueo confirmado durante esa espera no lo
    # vio el chequeo de arriba, y su propio DELETE de follows corrio antes de que
    # esta fila existiera, dejando bloqueo y follow vivos a la vez (CA.3).
    # El lock del par se toma recien aca -sostenerlo sobre el HTTP haria esperar
    # a POST /blocks toda esa ida y vuelta- y no se suelta hasta el commit, asi
    # que de este punto en adelante nadie mas puede insertar el bloqueo y el
    # segundo chequeo decide de verdad en vez de solo achicar la ventana.
    lock_user_pair(db, follower_id, user_id)
    if _pair_is_blocked(db, follower_id, user_id):
        raise HTTPException(status_code=404, detail="User not found")

    db.add(follow)
    db.add(FollowRequestLog(follower_id=follower_id))
    if status == FollowStatus.ACCEPTED:
        # Mismo commit que el follow: si la carrera de abajo lo descarta, el
        # evento se descarta con él (H1, udesa-x#45).
        record_follow_accepted(db, follower_id, user_id)

    try:
        db.commit()
    except IntegrityError:
        # Dos dispositivos pueden superar juntos el chequeo inicial. La unicidad
        # de (follower, followee) decide la carrera y el perdedor responde con la
        # relación ya creada, manteniendo POST idempotente en vez de devolver 500.
        db.rollback()
        concurrent = (
            db.query(Follow)
            .filter(Follow.follower_id == follower_id, Follow.followee_id == user_id)
            .first()
        )
        if concurrent is None:
            raise
        return concurrent
    db.refresh(follow)
    return follow


@router.delete("/{user_id}", response_model=UnfollowResponse)
async def delete_follow(
    user_id: UUID,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Deja de seguir a user_id y lo saca de las listas propias (CA.3).

    Toma el lock del par antes de leer el follow para serializarse con
    PUT /lists/{id}/members, que chequea el follow bajo el mismo lock.
    """
    follower_id = UUID(current_user.sub)

    lock_user_pair(db, follower_id, user_id)
    existing = (
        db.query(Follow)
        .filter(Follow.follower_id == follower_id, Follow.followee_id == user_id)
        .first()
    )
    if existing is None:
        raise HTTPException(status_code=404, detail="Follow not found")

    db.delete(existing)
    remove_from_owner_lists(db, follower_id, user_id)
    db.commit()
    counts = follow_pair_counts(db, follower_id, user_id)
    return UnfollowResponse(
        viewerFollowingCount=counts.viewer_following,
        targetFollowersCount=counts.target_followers,
    )
