from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.models import FollowStatus


class FollowResponse(BaseModel):
    id: UUID
    follower_id: UUID
    followee_id: UUID
    status: FollowStatus
    created_at: datetime
    accepted_at: datetime | None

    model_config = {"from_attributes": True}


class UnfollowResponse(BaseModel):
    following: bool = False
    viewerFollowingCount: int
    targetFollowersCount: int


class ProfileSocialResponse(BaseModel):
    followersCount: int
    followingCount: int
    viewerFollowStatus: Literal["SELF", "NONE", "PENDING", "ACCEPTED"]
    canViewPosts: bool


class FollowListItem(BaseModel):
    id: UUID
    username: str
    displayName: str
    avatarUrl: str | None
    viewerFollowStatus: Literal["SELF", "NONE", "PENDING", "ACCEPTED"]


class FollowListResponse(BaseModel):
    items: list[FollowListItem]
    nextCursor: str | None
