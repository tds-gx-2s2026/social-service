from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import AuthenticatedContext, get_current_user, get_user_privacy
from app.database import get_db
from app.models import Follow, FollowRequestLog, FollowStatus, UserStats
from app.schemas import FollowResponse, UnfollowResponse

router = APIRouter(prefix="/follows", tags=["follows"])

RATE_LIMIT_MAX_REQUESTS = 50
RATE_LIMIT_WINDOW = timedelta(hours=1)


def _ensure_stats_row(db: Session, user_id: str) -> None:
    exists = db.query(UserStats).filter(UserStats.user_id == user_id).first()
    if exists is None:
        db.add(UserStats(user_id=user_id))
        db.flush()


def _increment_counts(db: Session, follower_id: str, followee_id: str) -> None:
    _ensure_stats_row(db, follower_id)
    _ensure_stats_row(db, followee_id)
    db.query(UserStats).filter(UserStats.user_id == follower_id).update(
        {UserStats.following_count: UserStats.following_count + 1}
    )
    db.query(UserStats).filter(UserStats.user_id == followee_id).update(
        {UserStats.followers_count: UserStats.followers_count + 1}
    )


def _decrement_counts(db: Session, follower_id: str, followee_id: str) -> None:
    db.query(UserStats).filter(UserStats.user_id == follower_id).update(
        {UserStats.following_count: UserStats.following_count - 1}
    )
    db.query(UserStats).filter(UserStats.user_id == followee_id).update(
        {UserStats.followers_count: UserStats.followers_count - 1}
    )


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

    db.add(follow)
    db.add(FollowRequestLog(follower_id=follower_id))

    if status == FollowStatus.ACCEPTED:
        _increment_counts(db, follower_id, user_id)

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

    was_accepted = existing.status == FollowStatus.ACCEPTED

    db.delete(existing)
    if was_accepted:
        _decrement_counts(db, follower_id, user_id)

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
