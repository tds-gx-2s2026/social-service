import base64
import binascii
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, or_
from sqlalchemy.orm import InstrumentedAttribute, Session

from app.auth import AuthenticatedContext, get_current_user, get_profiles_batch, get_user_privacy
from app.database import get_db
from app.follow_counts import follow_counts
from app.models import Block, Follow, FollowStatus
from app.schemas import FollowListItem, FollowListResponse, ProfileSocialResponse

router = APIRouter(prefix="/profiles", tags=["profiles"])

PAGE_SIZE = 20


@router.get("/{user_id}/social", response_model=ProfileSocialResponse)
async def profile_social(
    user_id: UUID,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProfileSocialResponse:
    """Estado social del perfil visto por el usuario autenticado.

    Social decide si la relación habilita los posts; no confía en una marca de
    privacidad ni en un viewer id enviados por Mobile.
    """
    viewer_id = UUID(current_user.sub)

    blocked = (
        db.query(Block)
        .filter(
            or_(
                (Block.blocker_id == viewer_id) & (Block.blocked_id == user_id),
                (Block.blocker_id == user_id) & (Block.blocked_id == viewer_id),
            )
        )
        .first()
    )
    if blocked is not None:
        # Igual que el requisito de bloqueo: no revela si el perfil existe.
        raise HTTPException(status_code=404, detail="Profile not found")

    follow = None
    if viewer_id != user_id:
        follow = (
            db.query(Follow)
            .filter(Follow.follower_id == viewer_id, Follow.followee_id == user_id)
            .first()
        )

    counts = follow_counts(db, user_id)
    is_private = await get_user_privacy(str(user_id))
    follow_status = (
        "SELF" if viewer_id == user_id else follow.status.value if follow is not None else "NONE"
    )
    can_view_posts = (
        viewer_id == user_id
        or not is_private
        or (follow is not None and follow.status == FollowStatus.ACCEPTED)
    )

    return ProfileSocialResponse(
        followersCount=counts.followers,
        followingCount=counts.following,
        viewerFollowStatus=follow_status,
        canViewPosts=can_view_posts,
    )


def _encode_cursor(accepted_at: datetime, item_id: UUID) -> str:
    raw = f"{accepted_at.isoformat()}|{item_id}"
    return base64.urlsafe_b64encode(raw.encode()).decode()


def _decode_cursor(cursor: str | None) -> tuple[datetime, UUID] | None:
    if cursor is None:
        return None
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        ts_part, id_part = raw.split("|")
        return datetime.fromisoformat(ts_part), UUID(id_part)
    except (ValueError, binascii.Error):
        raise HTTPException(status_code=400, detail="Invalid cursor")


def _blocked_ids(db: Session, viewer_id: UUID) -> set[UUID]:
    blocked = {
        blocked_id
        for (blocked_id,) in db.query(Block.blocked_id).filter(Block.blocker_id == viewer_id)
    }
    blocked.update(
        blocker_id
        for (blocker_id,) in db.query(Block.blocker_id).filter(Block.blocked_id == viewer_id)
    )
    return blocked


async def _list_connections(
    user_id: UUID,
    anchor_column: InstrumentedAttribute,
    other_column: InstrumentedAttribute,
    current_user: AuthenticatedContext,
    cursor: str | None,
    db: Session,
) -> FollowListResponse:
    viewer_id = UUID(current_user.sub)

    blocked_between = (
        db.query(Block)
        .filter(
            or_(
                (Block.blocker_id == viewer_id) & (Block.blocked_id == user_id),
                (Block.blocker_id == user_id) & (Block.blocked_id == viewer_id),
            )
        )
        .first()
    )
    if blocked_between is not None:
        raise HTTPException(status_code=404, detail="Profile not found")

    cursor_value = _decode_cursor(cursor)
    query = db.query(Follow).filter(
        anchor_column == user_id, Follow.status == FollowStatus.ACCEPTED
    )
    if cursor_value is not None:
        cursor_time, cursor_id = cursor_value
        query = query.filter(
            or_(
                Follow.accepted_at < cursor_time,
                and_(Follow.accepted_at == cursor_time, Follow.id < cursor_id),
            )
        )

    rows = query.order_by(Follow.accepted_at.desc(), Follow.id.desc()).limit(PAGE_SIZE + 1).all()
    has_more = len(rows) > PAGE_SIZE
    page_rows = rows[:PAGE_SIZE]

    other_attr = other_column.key
    blocked_ids = _blocked_ids(db, viewer_id)
    visible_ids = [
        getattr(row, other_attr) for row in page_rows if getattr(row, other_attr) not in blocked_ids
    ]

    viewer_statuses = {}
    if visible_ids:
        viewer_statuses = dict(
            db.query(Follow.followee_id, Follow.status).filter(
                Follow.follower_id == viewer_id, Follow.followee_id.in_(visible_ids)
            )
        )

    profiles = (
        await get_profiles_batch([str(item_id) for item_id in visible_ids]) if visible_ids else {}
    )

    items = []
    for item_id in visible_ids:
        profile = profiles.get(str(item_id))
        if profile is None:
            continue
        if item_id == viewer_id:
            follow_status = "SELF"
        elif item_id in viewer_statuses:
            follow_status = viewer_statuses[item_id].value
        else:
            follow_status = "NONE"
        items.append(
            FollowListItem(
                id=item_id,
                username=profile["username"],
                displayName=profile["displayName"],
                avatarUrl=profile.get("avatarUrl"),
                viewerFollowStatus=follow_status,
            )
        )

    next_cursor = (
        _encode_cursor(page_rows[-1].accepted_at, page_rows[-1].id)
        if has_more and page_rows
        else None
    )

    return FollowListResponse(items=items, nextCursor=next_cursor)


@router.get("/{user_id}/followers", response_model=FollowListResponse)
async def list_followers(
    user_id: UUID,
    cursor: str | None = None,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FollowListResponse:
    return await _list_connections(
        user_id=user_id,
        anchor_column=Follow.followee_id,
        other_column=Follow.follower_id,
        current_user=current_user,
        cursor=cursor,
        db=db,
    )


@router.get("/{user_id}/following", response_model=FollowListResponse)
async def list_following(
    user_id: UUID,
    cursor: str | None = None,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FollowListResponse:
    return await _list_connections(
        user_id=user_id,
        anchor_column=Follow.follower_id,
        other_column=Follow.followee_id,
        current_user=current_user,
        cursor=cursor,
        db=db,
    )
