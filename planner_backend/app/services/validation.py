import calendar
from collections import Counter
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.schemas.campaign import Campaign, CampaignBrief, CampaignItem


@dataclass(frozen=True)
class Issue:
    code: str
    message: str
    item_id: str | None = None
    severity: str = "error"   # "error" blocks saving; "warning" is shown for review


class MixConflict(Exception):
    """Raised when a new mix asks for fewer items of a type than are locked."""
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def has_errors(issues: list[Issue]) -> bool:
    return any(i.severity == "error" for i in issues)


def month_bounds(month: str) -> tuple[date, date]:
    """First and last day of 'YYYY-MM'. Handles leap years via calendar.monthrange."""
    year, mon = int(month[:4]), int(month[5:7])
    last = calendar.monthrange(year, mon)[1]
    return date(year, mon, 1), date(year, mon, last)


# ---------- brief validation ----------

def validate_brief(brief: CampaignBrief) -> list[Issue]:
    issues: list[Issue] = []
    try:
        ZoneInfo(brief.timezone)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        issues.append(Issue("INVALID_TIMEZONE", f"'{brief.timezone}' is not a valid IANA time zone."))
    start, end = month_bounds(brief.month)
    if not start <= brief.event_date <= end:
        issues.append(Issue("EVENT_OUTSIDE_MONTH",
                            f"Event date {brief.event_date} is not inside {brief.month}."))
    return issues


# ---------- plan validation ----------

REQUIRED_TEXT_FIELDS = ("working_title", "purpose", "angle", "cta", "generation_brief")


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def _check_item_dates(c: Campaign, item: CampaignItem, start: date, end: date) -> list[Issue]:
    out: list[Issue] = []
    d = item.planned_date
    if not start <= d <= end:
        out.append(Issue("DATE_OUTSIDE_MONTH", f"{d} is outside {c.month}.", item.id))
    if c.constraints.no_weekends and d.weekday() >= 5:
        out.append(Issue("WEEKEND_DATE", f"{d} is a weekend.", item.id))
    if d in c.constraints.blackout_dates:
        out.append(Issue("BLACKOUT_DATE", f"{d} is a blackout date.", item.id))
    embargo = c.constraints.embargo_date
    if embargo and item.content_type == "press_release" and d < embargo:
        out.append(Issue("EMBARGO_VIOLATION",
                         f"Press release planned {d}, before embargo {embargo}.", item.id))
    if item.stage == "pre_event" and d >= c.event_date:
        out.append(Issue("STAGE_DATE_MISMATCH", "pre_event item must be before the event date.", item.id))
    if item.stage == "event_day" and d != c.event_date:
        out.append(Issue("STAGE_DATE_MISMATCH", "event_day item must be on the event date.", item.id))
    if item.stage == "post_event" and d <= c.event_date:
        out.append(Issue("STAGE_DATE_MISMATCH", "post_event item must be after the event date.", item.id))
    return out


def _check_dependencies(items: list[CampaignItem]) -> list[Issue]:
    out: list[Issue] = []
    by_id = {i.id: i for i in items}
    for item in items:
        for dep_id in item.depends_on_item_ids:
            dep = by_id.get(dep_id)
            if dep is None:
                out.append(Issue("DEPENDENCY_MISSING", f"Depends on unknown item {dep_id}.", item.id))
            elif dep.planned_date > item.planned_date:
                out.append(Issue("DEPENDENCY_ORDER",
                                 f"Depends on {dep_id}, which is planned later.", item.id))
    # cycle detection (DFS with colours)
    WHITE, GREY, BLACK = 0, 1, 2
    colour = {i.id: WHITE for i in items}

    def visit(node_id: str) -> bool:
        colour[node_id] = GREY
        for nxt in by_id[node_id].depends_on_item_ids:
            if nxt not in by_id:
                continue
            if colour[nxt] == GREY:
                return True
            if colour[nxt] == WHITE and visit(nxt):
                return True
        colour[node_id] = BLACK
        return False

    for item in items:
        if colour[item.id] == WHITE and visit(item.id):
            out.append(Issue("DEPENDENCY_CYCLE", "Dependencies contain a cycle.", item.id))
            break
    return out


def validate_plan(c: Campaign) -> list[Issue]:
    issues: list[Issue] = []
    start, end = month_bounds(c.month)

    # 1. exact counts, per requested type and any unrequested type
    actual = Counter(i.content_type for i in c.items)
    for ctype in set(c.requested_mix) | set(actual):
        want, got = c.requested_mix.get(ctype, 0), actual.get(ctype, 0)
        if want != got:
            issues.append(Issue("COUNT_MISMATCH", f"{ctype}: requested {want}, plan has {got}."))

    # 2. unique ids
    seen: set[str] = set()
    for item in c.items:
        if item.id in seen:
            issues.append(Issue("DUPLICATE_ID", f"Duplicate item id {item.id}.", item.id))
        seen.add(item.id)

    # 3. per-item rules
    for item in c.items:
        for name in REQUIRED_TEXT_FIELDS:
            if not getattr(item, name).strip():
                issues.append(Issue("MISSING_FIELD", f"'{name}' is empty.", item.id))
        if not item.key_points:
            issues.append(Issue("MISSING_FIELD", "'key_points' is empty.", item.id))
        issues.extend(_check_item_dates(c, item, start, end))

    # 4. dependencies
    issues.extend(_check_dependencies(c.items))

    # 5. near-duplicate angles / titles -> warning for human review
    for a_idx in range(len(c.items)):
        for b_idx in range(a_idx + 1, len(c.items)):
            a, b = c.items[a_idx], c.items[b_idx]
            ratio = SequenceMatcher(None, _norm(a.angle), _norm(b.angle)).ratio()
            if ratio >= 0.85:
                issues.append(Issue("DUPLICATE_ANGLE",
                                    f"Items {a.id} and {b.id} have near-identical angles.",
                                    b.id, severity="warning"))
    return issues


# ---------- lock safety ----------

def check_locks(previous: list[CampaignItem], proposed: list[CampaignItem]) -> list[Issue]:
    """Every locked previous item must appear unchanged in the proposed list."""
    issues: list[Issue] = []
    proposed_by_id = {i.id: i for i in proposed}
    for old in previous:
        if not old.locked:
            continue
        new = proposed_by_id.get(old.id)
        if new is None:
            issues.append(Issue("LOCKED_ITEM_REMOVED", "A locked item is missing.", old.id))
        elif old.model_dump(mode="json") != new.model_dump(mode="json"):
            issues.append(Issue("LOCKED_ITEM_CHANGED", "A locked item was modified.", old.id))
    return issues


def check_mix_against_locks(new_mix: dict[str, int], items: list[CampaignItem]) -> None:
    """Raise MixConflict if locked items of a type exceed the new target."""
    locked = Counter(i.content_type for i in items if i.locked)
    for ctype, n in locked.items():
        target = new_mix.get(ctype, 0)
        if n > target:
            raise MixConflict(f"{n} locked {ctype} item(s) exceed the new target of {target}.")