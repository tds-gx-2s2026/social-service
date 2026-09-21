from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.auth import AuthenticatedContext, get_current_user, verify_internal_service
from app.database import get_db
from app.models import Block, Follow, FollowStatus

router = APIRouter(prefix="/internal", tags=["internal"])


@router.post(
    "/users/{user_id}/accept-pending-follows",
    status_code=200,
    dependencies=[Depends(verify_internal_service)],
)
async def accept_all_pending(
    user_id: str,
    db: Session = Depends(get_db),
):
    pending = (
        db.query(Follow)
        .filter(Follow.followee_id == user_id, Follow.status == FollowStatus.PENDING)
        .all()
    )

    now = datetime.now(UTC)
    for follow in pending:
        follow.status = FollowStatus.ACCEPTED
        follow.accepted_at = now

    db.commit()
    return {"accepted": len(pending)}


@router.post(
    "/users/{user_id}/deleted",
    status_code=200,
    dependencies=[Depends(verify_internal_service)],
)
async def delete_user(
    user_id: UUID,
    db: Session = Depends(get_db),
):
    """Borra todas las relaciones de follow del usuario en ambas direcciones.

    Efecto: elimina todas las filas de `follows` donde `follower_id == user_id`
    o `followee_id == user_id`, sin importar el status.

    No toca `blocks` ni `follow_request_log`.

    Idempotente: llamarlo dos veces devuelve 200 y la segunda vez borra 0.
    """
    deleted_count = (
        db.query(Follow)
        .filter(or_(Follow.follower_id == user_id, Follow.followee_id == user_id))
        .delete()
    )

    db.commit()
    return {"deletedFollows": deleted_count}


@router.get("/feed-authors")
def feed_authors(
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Autores que el actor puede consumir en su feed.

    El viewer siempre se deriva del Bearer validado: nunca se acepta un id
    arbitrario en la URL. Los bloqueos en cualquiera de las dos direcciones
    excluyen al autor aunque exista un follow aceptado.
    """
    viewer_id = UUID(current_user.sub)
    blocked_ids = {
        str(blocked_id)
        for (blocked_id,) in db.query(Block.blocked_id.label("blocked_id")).filter(
            Block.blocker_id == viewer_id
        )
    }
    blocked_ids.update(
        str(blocker_id)
        for (blocker_id,) in db.query(Block.blocker_id.label("blocker_id")).filter(
            Block.blocked_id == viewer_id
        )
    )
    author_ids = [
        str(followee_id)
        for (followee_id,) in db.query(Follow.followee_id)
        .filter(
            Follow.follower_id == viewer_id,
            Follow.status == FollowStatus.ACCEPTED,
        )
        .order_by(Follow.followee_id)
        if str(followee_id) not in blocked_ids
    ]
    excluded_ids = {str(viewer_id), *author_ids, *blocked_ids}
    suggestions = [
        str(followee_id)
        for followee_id, _followers in db.query(
            Follow.followee_id, func.count(Follow.id).label("followers")
        )
        .filter(Follow.status == FollowStatus.ACCEPTED)
        .group_by(Follow.followee_id)
        .order_by(func.count(Follow.id).desc(), Follow.followee_id)
        .limit(20)
        if str(followee_id) not in excluded_ids
    ][:5]
    return {"authorIds": author_ids, "suggestionIds": suggestions}
