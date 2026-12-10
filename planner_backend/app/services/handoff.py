import hashlib
from typing import Any, Protocol

from app.errors import PlannerError
from app.schemas.campaign import Campaign, CampaignItem

PLATFORM_KEYS = {"blog", "linkedin", "twitter", "instagram", "facebook", "email",
                 "wordpress", "medium", "substack", "ghost", "custom"}

DEFAULT_PLATFORM = {
    "blog_post": "blog", "social_media": "linkedin", "email": "email", "case_study": "blog",
    "thought_leadership": "linkedin", "press_release": "custom", "video_script": "custom",
    "landing_page": "custom", "geo_content_brief": "custom",
}
TONE = {"email": "conversational", "social_media": "conversational", "video_script": "conversational",
        "thought_leadership": "authoritative"}                      # default: professional
LENGTH = {"social_media": "short", "email": "short", "video_script": "short",
          "case_study": "long", "thought_leadership": "long"}       # default: medium
SEO_TYPES = {"blog_post", "landing_page", "geo_content_brief"}

# Which format_details keys may be forwarded per type (whitelist: nothing is invented here).
FORMAT_KEYS = {
    "email": ["email_goal", "email_subject", "email_cta", "segment"],
    "press_release": ["announcement_type", "key_quote", "company_boilerplate",
                      "embargo_date", "press_contact"],
    "video_script": ["video_type", "duration_target", "hook_style", "scenes", "visual_direction"],
    "case_study": ["client_permission", "problem", "solution", "verified_results"],
    "geo_content_brief": ["target_question", "reference_url", "verified_brand_facts"],
}


class ContentCreationGateway(Protocol):
    """Replace with a real HTTP adapter that calls IcyQuill's POST /api/workflows."""
    def create_workflow(self, request: dict[str, Any], idempotency_key: str) -> str: ...


class MockContentCreationGateway:
    def create_workflow(self, request: dict[str, Any], idempotency_key: str) -> str:
        digest = hashlib.sha256(idempotency_key.encode()).hexdigest()[:12]
        return f"mock-workflow-{digest}"      # clearly labelled; nothing is generated or published


def idempotency_key(campaign: Campaign, item: CampaignItem) -> str:
    return f"{campaign.id}:{item.id}:{item.revision}"


def is_draft_stale(item: CampaignItem) -> bool:
    return item.draft_revision is not None and item.revision > item.draft_revision


def handoff_blockers(item: CampaignItem) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if item.workflow_id:
        out.append(("DUPLICATE_DRAFT",
                    f"A draft request already exists for this item ({item.workflow_id}). "
                    "No second request will be sent."))
    elif item.status != "approved":
        out.append(("NOT_APPROVED", "Approve the item before creating a draft."))
    gaps = [g.field for g in item.verification_needed if g.blocking]
    if gaps:
        out.append(("FACTS_UNRESOLVED", "Resolve these factual gaps first: " + ", ".join(gaps) + "."))
    return out


def assert_handoff_ready(item: CampaignItem, campaign_revision: int | None = None) -> None:
    blockers = handoff_blockers(item)
    if blockers:
        code, message = blockers[0]
        raise PlannerError(code, message, 409, campaign_revision)


def build_workflow_request(campaign: Campaign, item: CampaignItem) -> dict[str, Any]:
    channel = item.channel.strip().lower()
    platform = channel if channel in PLATFORM_KEYS else DEFAULT_PLATFORM[item.content_type]
    label = item.content_type.replace("_", " ")
    stage = item.stage.replace("_", "-")
    points = "; ".join(item.key_points)
    prompt = (
        f"Write a {stage} {label} titled '{item.working_title}'. Angle: {item.angle}. "
        f"Key points: {points}. Use only the supplied verified facts; do not invent quotes, "
        f"statistics, names or results. End with this call to action: {item.cta}."
    )
    context: dict[str, Any] = {
        "campaign_id": campaign.id,
        "planner_item_id": item.id,
        "campaign_goal": campaign.objective,
        "campaign_stage": item.stage,
        "planned_date": item.planned_date.isoformat(),
        "angle": item.angle,
        "cta": item.cta,
        "key_points": item.key_points,
        "verified_facts": item.verified_facts,
        "verification_needed": [g.field for g in item.verification_needed],  # non-blocking leftovers
        "display_channel": item.channel,        # metadata only, e.g. YouTube is not a platform key yet
    }
    for key in FORMAT_KEYS.get(item.content_type, []):
        if key in item.format_details and item.format_details[key].strip():
            context[key] = item.format_details[key]
    if item.content_type == "geo_content_brief":
        context["verified_brand_facts"] = item.verified_facts
    if item.content_type == "email":
        context.setdefault("email_cta", item.cta)

    return {
        "prompt": prompt,
        "topic": item.working_title,
        "content_type": item.content_type,
        "target_audience": item.audience,
        "tone": TONE.get(item.content_type, "professional"),
        "length": LENGTH.get(item.content_type, "medium"),
        "target_platforms": [platform],
        "target_keywords": [],
        "seo_priority": item.content_type in SEO_TYPES,
        "reference_url": item.format_details.get("reference_url", ""),
        "additional_context": context,
    }