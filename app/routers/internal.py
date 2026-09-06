from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Follow, FollowStatus, UserStats

router = APIRouter(prefix="/internal", tags=["internal"])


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


@router.post("/users/{user_id}/accept-pending-follows", status_code=200)
async def accept_all_pending(
    user_id: str,
    db: Session = Depends(get_db),
):
    pending = (
        db.query(Follow)
        .filter(Follow.followee_id == user_id, Follow.status == FollowStatus.PENDING)
        .all()
    )

    now = datetime.now(timezone.utc)
    for follow in pending:
        follow.status = FollowStatus.ACCEPTED
        follow.accepted_at = now
        _increment_counts(db, follow.follower_id, follow.followee_id)

    db.commit()
    return {"accepted": len(pending)}