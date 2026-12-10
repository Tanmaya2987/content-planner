from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel

from app.schemas.campaign import (
    Campaign, Constraints, ContentType, Stage, VerificationGap,
)


class ErrorDetail(BaseModel):
    code: str
    message: str
    campaignRevision: int | None = None
    details: Any = None


class ErrorResponse(BaseModel):
    error: ErrorDetail


class CreatedResponse(BaseModel):
    id: str
    status: str
    revision: int


class CountRow(BaseModel):
    content_type: str
    requested: int
    actual: int


class IssueOut(BaseModel):
    code: str
    message: str
    item_id: str | None = None
    severity: str


class ValidationSummary(BaseModel):
    valid: bool
    issues: list[IssueOut]


class CampaignView(BaseModel):
    campaign: Campaign
    counts: list[CountRow]
    validation: ValidationSummary


class CampaignListEntry(BaseModel):
    id: str
    title: str
    month: str
    event_date: date
    status: str
    revision: int
    item_count: int
    requested_total: int
    updated_at: datetime


class GenerateRequest(BaseModel):
    expected_revision: int | None = None


class CampaignPatch(BaseModel):
    expected_revision: int | None = None
    title: str | None = None
    month: str | None = None
    timezone: str | None = None
    event_date: date | None = None
    description: str | None = None
    objective: str | None = None
    audience: str | None = None
    primary_cta: str | None = None
    channels: list[str] | None = None
    verified_facts: list[str] | None = None
    requested_mix: dict[ContentType, int] | None = None
    constraints: Constraints | None = None


class ItemPatch(BaseModel):
    expected_revision: int | None = None
    working_title: str | None = None
    planned_date: date | None = None
    stage: Stage | None = None
    channel: str | None = None
    audience: str | None = None
    purpose: str | None = None
    angle: str | None = None
    key_points: list[str] | None = None
    cta: str | None = None
    success_indicator: str | None = None
    generation_brief: str | None = None
    verified_facts: list[str] | None = None
    verification_needed: list[VerificationGap] | None = None
    format_details: dict[str, str] | None = None
    status: Literal["proposed", "approved"] | None = None   # draft_created is system-only
    locked: bool | None = None


class DraftPreview(BaseModel):
    ready: bool
    blockers: list[str]
    request: dict[str, Any]


class DraftResponse(BaseModel):
    workflow_id: str
    mock: bool = True
    request: dict[str, Any]
    campaign: CampaignView