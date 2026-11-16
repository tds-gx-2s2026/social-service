"""Private mutes. No follow changes, profile restrictions or events."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import AuthenticatedContext, get_current_user
from app.cursors import decode_cursor
from app.database import get_db
from app.hydrated_pages import fill_hydrated_page
from app.identity_profiles import assert_user_exists, get_profiles_batch
from app.models import Mute
from app.schemas import MuteListItem, MuteListResponse, MuteResponse

router = APIRouter(prefix="/mutes", tags=["mutes"])


@router.post("/{user_id}", status_code=201, response_model=MuteResponse)
async def create_mute(
    user_id: UUID,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    actor = UUID(current_user.sub)
    if actor == user_id:
        raise HTTPException(status_code=400, detail="Cannot mute yourself")

    def existing():
        return db.query(Mute).filter(Mute.muter_id == actor, Mute.muted_id == user_id).first()

    if existing() is not None:
        return {"muted": True}
    await assert_user_exists(str(user_id))
    db.add(Mute(muter_id=actor, muted_id=user_id))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if existing() is None:
            raise
    return {"muted": True}


@router.delete("/{user_id}", response_model=MuteResponse)
def delete_mute(
    user_id: UUID,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    db.query(Mute).filter(Mute.muter_id == UUID(current_user.sub), Mute.muted_id == user_id).delete(
        synchronize_session=False
    )
    db.commit()
    return {"muted": False}


@router.get("", response_model=MuteListResponse)
async def list_mutes(
    cursor: str | None = None,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    def rows(after, limit):
        q = db.query(Mute).filter(Mute.muter_id == UUID(current_user.sub))
        if after:
            at, id_ = after
            q = q.filter(or_(Mute.created_at < at, and_(Mute.created_at == at, Mute.id < id_)))
        return q.order_by(Mute.created_at.desc(), Mute.id.desc()).limit(limit).all()

    entries, next_cursor = await fill_hydrated_page(
        fetch_rows=rows,
        profile_id=lambda x: x.muted_id,
        keyset=lambda x: (x.created_at, x.id),
        fetch_profiles=get_profiles_batch,
        after=decode_cursor(cursor),
        max_passes=5,
    )
    return MuteListResponse(
        items=[
            MuteListItem(
                id=row.muted_id,
                username=p["username"],
                displayName=p["displayName"],
                avatarUrl=p.get("avatarUrl"),
                mutedAt=row.created_at,
            )
            for row, p in entries
        ],
        nextCursor=next_cursor,
    )
