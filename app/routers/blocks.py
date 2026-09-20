from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import AuthenticatedContext, get_current_user
from app.database import get_db
from app.identity_profiles import assert_user_exists
from app.models import Block, Follow
from app.schemas import BlockResponse, UnblockResponse

router = APIRouter(prefix="/blocks", tags=["blocks"])


@router.post("/{user_id}", response_model=BlockResponse, status_code=201)
async def create_block(
    user_id: UUID,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Bloquea a user_id y rompe la relacion de seguimiento en ambos sentidos.

    Los contadores no se tocan: app/follow_counts.py los deriva de los follows
    ACCEPTED, asi que borrar las filas ya deja los numeros correctos.
    """
    blocker_id = UUID(current_user.sub)

    if blocker_id == user_id:
        raise HTTPException(status_code=400, detail="Cannot block yourself")

    existing = (
        db.query(Block).filter(Block.blocker_id == blocker_id, Block.blocked_id == user_id).first()
    )
    if existing is not None:
        return existing

    await assert_user_exists(str(user_id))

    # CA.3: cae la relacion en cualquier direccion y en cualquier estado. Una
    # solicitud PENDING viva dejaria al bloqueado volver a entrar aceptandola.
    db.query(Follow).filter(
        or_(
            and_(Follow.follower_id == blocker_id, Follow.followee_id == user_id),
            and_(Follow.follower_id == user_id, Follow.followee_id == blocker_id),
        )
    ).delete(synchronize_session=False)

    block = Block(blocker_id=blocker_id, blocked_id=user_id)
    db.add(block)

    try:
        db.commit()
    except IntegrityError:
        # Mismo criterio que POST /follows: la unicidad del par decide la
        # carrera entre dos dispositivos y el perdedor devuelve el bloqueo ya
        # creado, manteniendo el POST idempotente en vez de un 500.
        db.rollback()
        concurrent = (
            db.query(Block)
            .filter(Block.blocker_id == blocker_id, Block.blocked_id == user_id)
            .first()
        )
        if concurrent is None:
            raise
        return concurrent

    db.refresh(block)
    return block


@router.delete("/{user_id}", response_model=UnblockResponse)
async def delete_block(
    user_id: UUID,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Levanta el bloqueo propio. No restaura los follows que CA.3 elimino."""
    blocker_id = UUID(current_user.sub)

    existing = (
        db.query(Block).filter(Block.blocker_id == blocker_id, Block.blocked_id == user_id).first()
    )
    if existing is None:
        raise HTTPException(status_code=404, detail="Block not found")

    db.delete(existing)
    db.commit()
    return UnblockResponse()
