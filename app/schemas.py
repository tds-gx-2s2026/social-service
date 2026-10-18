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


class BlockResponse(BaseModel):
    id: UUID
    blocker_id: UUID
    blocked_id: UUID
    created_at: datetime

    model_config = {"from_attributes": True}


class UnblockResponse(BaseModel):
    blocked: bool = False


class BlockListItem(BaseModel):
    id: UUID
    username: str
    displayName: str
    avatarUrl: str | None
    blockedAt: datetime


class BlockListResponse(BaseModel):
    items: list[BlockListItem]
    nextCursor: str | None


class FollowListItem(BaseModel):
    id: UUID
    username: str
    displayName: str
    avatarUrl: str | None
    viewerFollowStatus: Literal["SELF", "NONE", "PENDING", "ACCEPTED"]


class FollowListResponse(BaseModel):
    items: list[FollowListItem]
    nextCursor: str | None


class FollowRequestItem(BaseModel):
    id: UUID
    username: str
    displayName: str
    avatarUrl: str | None
    requestedAt: datetime


class FollowRequestListResponse(BaseModel):
    items: list[FollowRequestItem]
    nextCursor: str | None


class FollowRequestApproveResponse(BaseModel):
    status: Literal["ACCEPTED"] = "ACCEPTED"
    followersCount: int


class FollowRequestRejectResponse(BaseModel):
    rejected: bool = True
