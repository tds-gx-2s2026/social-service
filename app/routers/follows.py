from datetime import UTC
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import AuthenticatedContext, get_current_user, get_user_privacy
from app.database import get_db
from app.models import Follow, FollowStatus
from app.schemas import FollowResponse, UnfollowResponse

router = APIRouter(prefix="/follows", tags=["follows"])


@router.post("/{user_id}", response_model=FollowResponse, status_code=201)
async def create_follow(
    user_id: str,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    follower_id = current_user.sub

    if follower_id == user_id:
        raise HTTPException(status_code=400, detail="Cannot follow yourself")

    existing = (
        db.query(Follow)
        .filter(Follow.follower_id == follower_id, Follow.followee_id == user_id)
        .first()
    )
    if existing is not None:
        return existing

    is_private = await get_user_privacy(user_id)
    status = FollowStatus.PENDING if is_private else FollowStatus.ACCEPTED

    follow = Follow(
        follower_id=follower_id,
        followee_id=user_id,
        status=status,
    )
    if status == FollowStatus.ACCEPTED:
        from datetime import datetime

        follow.accepted_at = datetime.now(UTC)

    db.add(follow)
    db.commit()
    db.refresh(follow)
    return follow


@router.delete("/{user_id}", response_model=UnfollowResponse)
async def delete_follow(
    user_id: UUID,
    current_user: AuthenticatedContext = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    follower_id = UUID(current_user.sub)

    existing = (
        db.query(Follow)
        .filter(Follow.follower_id == follower_id, Follow.followee_id == user_id)
        .first()
    )
    if existing is None:
        raise HTTPException(status_code=404, detail="Follow not found")

    db.delete(existing)
    db.commit()
    viewer_following_count = (
        db.query(Follow)
        .filter(
            Follow.follower_id == follower_id,
            Follow.status == FollowStatus.ACCEPTED,
        )
        .count()
    )
    target_followers_count = (
        db.query(Follow)
        .filter(
            Follow.followee_id == user_id,
            Follow.status == FollowStatus.ACCEPTED,
        )
        .count()
    )
    return UnfollowResponse(
        viewerFollowingCount=viewer_following_count,
        targetFollowersCount=target_followers_count,
    )
