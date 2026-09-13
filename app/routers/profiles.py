from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.auth import AuthenticatedContext, get_current_user, get_user_privacy
from app.database import get_db
from app.models import Block, Follow, FollowStatus, UserStats
from app.schemas import ProfileSocialResponse

router = APIRouter(prefix="/profiles", tags=["profiles"])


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

    stats = db.get(UserStats, user_id)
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
        followersCount=stats.followers_count if stats else 0,
        followingCount=stats.following_count if stats else 0,
        viewerFollowStatus=follow_status,
        canViewPosts=can_view_posts,
    )
