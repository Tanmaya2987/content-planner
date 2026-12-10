import re
import uuid
from datetime import date, datetime, timezone
from typing import Literal, get_args

from pydantic import BaseModel, Field, field_validator

ContentType = Literal[
    "blog_post", "social_media", "email", "case_study", "thought_leadership",
    "press_release", "video_script", "landing_page", "geo_content_brief",
]
CONTENT_TYPES: tuple[str, ...] = get_args(ContentType)

Stage = Literal["pre_event", "event_day", "post_event", "evergreen"]
Status = Literal["proposed", "approved", "draft_created"]  # never "published"
CampaignStatus = Literal["draft", "planned"]

SCHEMA_VERSION = "campaign-plan.v1"


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class VerificationGap(BaseModel):
    """A fact that is missing. Blocking gaps stop create-draft."""
    field: str
    reason: str
    blocking: bool = True


class Constraints(BaseModel):
    no_weekends: bool = False
    embargo_date: date | None = None          # applies to press releases
    blackout_dates: list[date] = Field(default_factory=list)


class Strategy(BaseModel):
    theme: str
    audience_journey: str
    assumptions: list[str] = Field(default_factory=list)


class CampaignItem(BaseModel):
    id: str = Field(default_factory=lambda: new_id("item"))
    content_type: ContentType
    working_title: str
    planned_date: date                         # editorial recommendation only
    stage: Stage
    channel: str
    audience: str
    purpose: str
    angle: str
    key_points: list[str] = Field(default_factory=list)
    cta: str
    success_indicator: str = ""
    generation_brief: str
    format_details: dict[str, str] = Field(default_factory=dict)  # e.g. duration_target, email_subject
    verified_facts: list[str] = Field(default_factory=list)
    verification_needed: list[VerificationGap] = Field(default_factory=list)
    depends_on_item_ids: list[str] = Field(default_factory=list)
    status: Status = "proposed"
    locked: bool = False
    workflow_id: str | None = None
    revision: int = 1
    draft_revision: int | None = None          # revision at the time a draft was created
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class CampaignBrief(BaseModel):
    """What the browser sends to create a campaign. No owner_id here on purpose."""
    title: str = Field(min_length=1, max_length=200)
    month: str                                 # "YYYY-MM"
    timezone: str                              # IANA name, checked in validation.py
    event_date: date
    description: str = Field(min_length=1, max_length=5000)
    objective: str = Field(min_length=1, max_length=1000)
    audience: str = Field(min_length=1, max_length=500)
    primary_cta: str = Field(min_length=1, max_length=200)
    channels: list[str] = Field(default_factory=list, max_length=20)
    verified_facts: list[str] = Field(default_factory=list, max_length=50)
    requested_mix: dict[ContentType, int]
    constraints: Constraints = Field(default_factory=Constraints)

    @field_validator("month")
    @classmethod
    def _month_format(cls, v: str) -> str:
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", v):
            raise ValueError("month must look like YYYY-MM")
        return v

    @field_validator("requested_mix")
    @classmethod
    def _mix_ok(cls, mix: dict) -> dict:
        if any(n < 0 or n > 40 for n in mix.values()):
            raise ValueError("each count must be between 0 and 40")
        total = sum(mix.values())
        if not 1 <= total <= 40:
            raise ValueError("total items must be between 1 and 40")
        return mix


class Campaign(CampaignBrief):
    schema_version: str = SCHEMA_VERSION
    id: str = Field(default_factory=lambda: new_id("campaign"))
    owner_id: str
    status: CampaignStatus = "draft"
    strategy: Strategy | None = None
    items: list[CampaignItem] = Field(default_factory=list)
    revision: int = 1
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)