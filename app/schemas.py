from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.models import FollowStatus, ReportReason, ReportStatus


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


class FollowCountsResponse(BaseModel):
    """Contadores para el detalle de usuario del Backoffice (udesa-x#53)."""

    followers: int
    following: int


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


class ReportCreate(BaseModel):
    reason: ReportReason


class ReportResponse(BaseModel):
    id: UUID
    reportedId: UUID = Field(validation_alias="reported_id")
    reason: ReportReason
    createdAt: datetime = Field(validation_alias="created_at")

    model_config = {"from_attributes": True}


class AdminReportItem(BaseModel):
    id: UUID
    reporterId: UUID = Field(validation_alias="reporter_id")
    reportedId: UUID = Field(validation_alias="reported_id")
    reason: ReportReason
    createdAt: datetime = Field(validation_alias="created_at")

    model_config = {"from_attributes": True}


class AdminReportListResponse(BaseModel):
    items: list[AdminReportItem]
    nextCursor: str | None


class AdminCaseReport(BaseModel):
    id: UUID
    reporterId: UUID = Field(validation_alias="reporter_id")
    reason: ReportReason
    createdAt: datetime = Field(validation_alias="created_at")

    model_config = {"from_attributes": True}


class AdminReportCase(BaseModel):
    reportedId: UUID
    reporterCount: int
    reportCount: int
    reasons: dict[ReportReason, int]
    lastReportedAt: datetime
    reports: list[AdminCaseReport]


class AdminReportCasePage(BaseModel):
    items: list[AdminReportCase]
    page: int
    hasNext: bool


class ReportClosedResponse(BaseModel):
    id: UUID
    status: ReportStatus
    resolvedAt: datetime = Field(validation_alias="resolved_at")
    resolvedBy: UUID = Field(validation_alias="resolved_by")

    model_config = {"from_attributes": True}


class CaseResolvedResponse(BaseModel):
    reportedId: UUID
    resolvedCount: int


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


class RelationshipResponse(BaseModel):
    mutualFollow: bool
    blocked: bool
    aFollowsB: bool
    bFollowsA: bool


class MuteListItem(BaseModel):
    id: UUID
    username: str
    displayName: str
    avatarUrl: str | None
    mutedAt: datetime


class MuteListResponse(BaseModel):
    items: list[MuteListItem]
    nextCursor: str | None


class MuteResponse(BaseModel):
    muted: bool


class ListItem(BaseModel):
    id: UUID
    name: str
    memberCount: int
    createdAt: datetime
    containsMember: bool | None = None


class ListCollectionResponse(BaseModel):
    items: list[ListItem]


class ListCreateRequest(BaseModel):
    name: str


class ListUpdateRequest(BaseModel):
    name: str


class ListMemberItem(BaseModel):
    id: UUID
    username: str
    displayName: str
    avatarUrl: str | None
    addedAt: datetime


class ListMemberListResponse(BaseModel):
    items: list[ListMemberItem]
    nextCursor: str | None


class ListMemberResponse(BaseModel):
    member: bool
