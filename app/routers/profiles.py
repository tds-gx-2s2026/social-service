import base64
import binascii
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import InstrumentedAttribute, Session

from app.auth import AuthenticatedContext, get_current_user, get_profiles_batch, get_user_privacy
from app.database import get_db
from app.follow_counts import follow_counts
from app.models import Block, Follow, FollowStatus
from app.schemas import FollowListItem, FollowListResponse, ProfileSocialResponse

router = APIRouter(prefix="/profiles", tags=["profiles"])

PAGE_SIZE = 20
# Tandas máximas por página: acota las llamadas a Identity cuando omite perfiles.
MAX_PAGE_PASSES = 3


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


def _visible_conditions(
    user_id: UUID,
    viewer_id: UUID,
    anchor_column: InstrumentedAttribute,
    other_column: InstrumentedAttribute,
) -> list:
    """Follows aceptados del perfil, sin los bloqueos en ninguna de las dos direcciones.

    El bloqueo se filtra en la consulta y no después del límite: así una página
    trae 20 usuarios que el viewer puede ver, no 20 menos los bloqueados.
    """
    return [
        anchor_column == user_id,
        Follow.status == FollowStatus.ACCEPTED,
        other_column.not_in(select(Block.blocked_id).where(Block.blocker_id == viewer_id)),
        other_column.not_in(select(Block.blocker_id).where(Block.blocked_id == viewer_id)),
    ]


def _follow_rows(
    db: Session, conditions: list, after: tuple[datetime, UUID] | None, limit: int
) -> list[Follow]:
    if after is not None:
        after_time, after_id = after
        conditions = [
            *conditions,
            or_(
                Follow.accepted_at < after_time,
                and_(Follow.accepted_at == after_time, Follow.id < after_id),
            ),
        ]
    return (
        db.query(Follow)
        .filter(*conditions)
        .order_by(Follow.accepted_at.desc(), Follow.id.desc())
        .limit(limit)
        .all()
    )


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

    conditions = _visible_conditions(user_id, viewer_id, anchor_column, other_column)
    other_attr = other_column.key
    after = _decode_cursor(cursor)
    page: list[tuple[UUID, dict]] = []
    has_more = False

    # Identity omite las cuentas suspendidas o eliminadas, así que una tanda puede
    # rendir menos de 20 usuarios: se completa con tandas nuevas, acotadas para no
    # encadenar llamadas a Identity sin techo.
    for _ in range(MAX_PAGE_PASSES):
        missing = PAGE_SIZE - len(page)
        rows = _follow_rows(db, conditions, after, missing + 1)
        has_more = len(rows) > missing
        batch = rows[:missing]
        if not batch:
            break

        other_ids = [getattr(row, other_attr) for row in batch]
        profiles = await get_profiles_batch([str(item_id) for item_id in other_ids])
        page.extend(
            (item_id, profiles[str(item_id)]) for item_id in other_ids if str(item_id) in profiles
        )
        # El cursor avanza sobre lo examinado: lo que Identity omitió no es visible,
        # y así la próxima página nunca saltea ni repite un usuario visible.
        after = (batch[-1].accepted_at, batch[-1].id)
        if not has_more or len(page) == PAGE_SIZE:
            break

    page_ids = [item_id for item_id, _ in page]
    viewer_statuses = {}
    if page_ids:
        viewer_statuses = dict(
            db.query(Follow.followee_id, Follow.status).filter(
                Follow.follower_id == viewer_id, Follow.followee_id.in_(page_ids)
            )
        )

    items = []
    for item_id, profile in page:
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
                avatarUrl=profile["avatarUrl"],
                viewerFollowStatus=follow_status,
            )
        )

    next_cursor = _encode_cursor(*after) if has_more and after is not None else None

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
