import re
from functools import lru_cache

from fastapi import Header

from app.config import Settings
from app.errors import PlannerError
from app.repositories.campaigns import (
    CampaignRepository, InMemoryCampaignRepository, MongoCampaignRepository,
)
from app.services.ai_provider import build_provider
from app.services.handoff import MockContentCreationGateway
from app.services.planner import PlannerService

_USER_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")


def get_current_user(x_dev_user: str | None = Header(default=None)) -> str:
    """Development identity adapter. IcyQuill will replace this with its bearer-session user."""
    if not x_dev_user or not _USER_RE.match(x_dev_user):
        raise PlannerError("UNAUTHENTICATED", "Send a valid X-Dev-User header (local dev sign-in).", 401)
    return x_dev_user


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def get_repository() -> CampaignRepository:
    s = get_settings()
    if s.repository == "mongo":
        return MongoCampaignRepository(s.mongodb_uri, s.mongodb_db)
    return InMemoryCampaignRepository()


@lru_cache
def get_service() -> PlannerService:
    s = get_settings()
    return PlannerService(get_repository(), build_provider(s.ai_provider),
                          MockContentCreationGateway(), max_attempts=s.ai_max_retries + 1)