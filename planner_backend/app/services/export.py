import csv
import io

from app.schemas.campaign import Campaign, utcnow
from app.services.handoff import is_draft_stale
from app.services.validation import has_errors, validate_plan

CSV_COLUMNS = [
    "campaign_id", "campaign_revision", "item_id", "planned_date", "content_type", "working_title",
    "stage", "channel", "purpose", "angle", "cta", "status", "locked", "factual_gap_count",
    "blocking_gap_count", "workflow_id", "draft_stale", "label",
]


def _safe(value: object) -> str:
    """Stop spreadsheet formula injection."""
    s = "" if value is None else str(value)
    return "'" + s if s[:1] in ("=", "+", "-", "@") else s


def export_json(c: Campaign) -> dict:
    issues = validate_plan(c)
    if not c.items:
        label = "NOT_GENERATED"
    elif has_errors(issues):
        label = "INVALID_PLAN"
    else:
        label = "PLANNED_NOT_PUBLISHED"
    data = c.model_dump(mode="json", exclude={"owner_id"})
    for raw, item in zip(data["items"], c.items):
        raw["draft_stale"] = is_draft_stale(item)
    return {
        "planned_not_published": True,
        "label": label,
        "exported_at": utcnow().isoformat(),
        "campaign_revision": c.revision,
        "requested_mix": c.requested_mix,
        "validation": [
            {"code": i.code, "message": i.message, "item_id": i.item_id, "severity": i.severity}
            for i in issues
        ],
        "campaign": data,
    }


def export_csv(c: Campaign) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    for i in c.items:
        writer.writerow({
            "campaign_id": c.id, "campaign_revision": c.revision, "item_id": i.id,
            "planned_date": i.planned_date.isoformat(), "content_type": i.content_type,
            "working_title": _safe(i.working_title), "stage": i.stage, "channel": _safe(i.channel),
            "purpose": _safe(i.purpose), "angle": _safe(i.angle), "cta": _safe(i.cta),
            "status": i.status, "locked": i.locked,
            "factual_gap_count": len(i.verification_needed),
            "blocking_gap_count": sum(1 for g in i.verification_needed if g.blocking),
            "workflow_id": i.workflow_id or "", "draft_stale": is_draft_stale(i),
            "label": "planned_not_published",
        })
    return buf.getvalue()