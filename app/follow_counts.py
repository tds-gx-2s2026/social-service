from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Follow, FollowStatus


@dataclass(frozen=True)
class FollowCounts:
    followers: int
    following: int


@dataclass(frozen=True)
class FollowPairCounts:
    viewer_following: int
    target_followers: int


def follow_counts(db: Session, user_id: UUID) -> FollowCounts:
    """Deriva contadores de la única fuente de verdad: follows ACCEPTED."""
    followers_query = (
        select(func.count(Follow.id))
        .where(Follow.followee_id == user_id, Follow.status == FollowStatus.ACCEPTED)
        .scalar_subquery()
    )
    following_query = (
        select(func.count(Follow.id))
        .where(Follow.follower_id == user_id, Follow.status == FollowStatus.ACCEPTED)
        .scalar_subquery()
    )
    # Una sola sentencia evita combinar dos snapshots si otra transacción limpia
    # relaciones por unfollow, bloqueo o eliminación entre ambos conteos.
    followers, following = db.query(followers_query, following_query).one()
    return FollowCounts(followers=followers, following=following)


def follow_pair_counts(db: Session, follower_id: UUID, followee_id: UUID) -> FollowPairCounts:
    """Deriva los dos contadores que devuelve unfollow en un único snapshot."""
    viewer_following_query = (
        select(func.count(Follow.id))
        .where(Follow.follower_id == follower_id, Follow.status == FollowStatus.ACCEPTED)
        .scalar_subquery()
    )
    target_followers_query = (
        select(func.count(Follow.id))
        .where(Follow.followee_id == followee_id, Follow.status == FollowStatus.ACCEPTED)
        .scalar_subquery()
    )
    viewer_following, target_followers = db.query(
        viewer_following_query, target_followers_query
    ).one()
    return FollowPairCounts(
        viewer_following=viewer_following,
        target_followers=target_followers,
    )
