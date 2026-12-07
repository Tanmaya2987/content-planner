from datetime import date

import pytest

from app.schemas.campaign import CampaignBrief
from app.services.validation import (
    MixConflict, check_locks, check_mix_against_locks, has_errors,
    month_bounds, validate_brief, validate_plan,
)


def codes(issues):
    return {i.code for i in issues}


# ---------- happy path ----------

def test_sample_plan_is_valid(campaign):
    issues = validate_plan(campaign)
    assert not has_errors(issues), issues


# ---------- counts ----------

def test_missing_item_breaks_count(campaign):
    campaign.items.pop()  # removes a blog
    assert "COUNT_MISMATCH" in codes(validate_plan(campaign))


def test_unrequested_type_detected(campaign):
    campaign.items[0].content_type = "email"
    assert "COUNT_MISMATCH" in codes(validate_plan(campaign))


# ---------- dates ----------

def test_weekend_rejected(campaign):
    campaign.items[0].planned_date = date(2026, 10, 3)  # Saturday
    assert "WEEKEND_DATE" in codes(validate_plan(campaign))


def test_date_outside_month(campaign):
    campaign.items[7].planned_date = date(2026, 11, 2)
    assert "DATE_OUTSIDE_MONTH" in codes(validate_plan(campaign))


def test_month_boundaries_and_leap_year():
    assert month_bounds("2028-02")[1] == date(2028, 2, 29)   # leap year
    assert month_bounds("2026-02")[1] == date(2026, 2, 28)
    assert month_bounds("2026-12") == (date(2026, 12, 1), date(2026, 12, 31))


def test_blackout_date(campaign):
    campaign.constraints.blackout_dates = [date(2026, 10, 13)]
    assert "BLACKOUT_DATE" in codes(validate_plan(campaign))


def test_press_release_before_embargo(campaign):
    campaign.items[2].planned_date = date(2026, 10, 9)
    assert "EMBARGO_VIOLATION" in codes(validate_plan(campaign))


def test_blog_before_embargo_is_allowed(campaign):
    # blogs on 2 and 6 Oct are fine: embargo only gates press releases
    assert "EMBARGO_VIOLATION" not in codes(validate_plan(campaign))


def test_stage_must_match_date(campaign):
    campaign.items[4].planned_date = date(2026, 10, 14)  # event_day not on event date
    assert "STAGE_DATE_MISMATCH" in codes(validate_plan(campaign))


# ---------- ids, fields, angles ----------

def test_duplicate_ids(campaign):
    campaign.items[1].id = "i1"
    assert "DUPLICATE_ID" in codes(validate_plan(campaign))


def test_missing_required_field(campaign):
    campaign.items[0].cta = "   "
    assert "MISSING_FIELD" in codes(validate_plan(campaign))


def test_duplicate_angle_is_warning_only(campaign):
    campaign.items[1].angle = campaign.items[0].angle
    issues = validate_plan(campaign)
    dup = [i for i in issues if i.code == "DUPLICATE_ANGLE"]
    assert dup and dup[0].severity == "warning"


# ---------- dependencies ----------

def test_dependency_missing(campaign):
    campaign.items[1].depends_on_item_ids = ["nope"]
    assert "DEPENDENCY_MISSING" in codes(validate_plan(campaign))


def test_dependency_pointing_forward(campaign):
    campaign.items[0].depends_on_item_ids = ["i8"]
    assert "DEPENDENCY_ORDER" in codes(validate_plan(campaign))


def test_dependency_cycle(campaign):
    campaign.items[5].depends_on_item_ids = ["i8"]  # i6 -> i8 -> i6
    assert "DEPENDENCY_CYCLE" in codes(validate_plan(campaign))


# ---------- locks ----------

def test_unchanged_locked_item_passes(campaign):
    campaign.items[1].locked = True
    previous = [i.model_copy(deep=True) for i in campaign.items]
    assert check_locks(previous, campaign.items) == []


def test_locked_item_changed_is_caught(campaign):
    campaign.items[1].locked = True
    previous = [i.model_copy(deep=True) for i in campaign.items]
    campaign.items[1].working_title = "Sneaky edit"
    assert "LOCKED_ITEM_CHANGED" in codes(check_locks(previous, campaign.items))


def test_locked_item_removed_is_caught(campaign):
    campaign.items[1].locked = True
    previous = [i.model_copy(deep=True) for i in campaign.items]
    del campaign.items[1]
    assert "LOCKED_ITEM_REMOVED" in codes(check_locks(previous, campaign.items))


def test_all_items_locked_is_fine(campaign):
    for i in campaign.items:
        i.locked = True
    previous = [i.model_copy(deep=True) for i in campaign.items]
    assert check_locks(previous, campaign.items) == []
    assert not has_errors(validate_plan(campaign))


def test_mix_conflict_when_locks_exceed_target(campaign):
    campaign.items[2].locked = True   # press release
    campaign.items[6].locked = True   # press release
    with pytest.raises(MixConflict) as exc:
        check_mix_against_locks({"blog_post": 4, "press_release": 1, "video_script": 2}, campaign.items)
    assert "press_release" in exc.value.message


def test_mix_ok_when_locks_fit(campaign):
    campaign.items[2].locked = True
    check_mix_against_locks({"blog_post": 4, "press_release": 1, "video_script": 2}, campaign.items)


# ---------- brief ----------

BRIEF = dict(
    title="T", month="2026-10", timezone="Asia/Kolkata", event_date=date(2026, 10, 15),
    description="d", objective="o", audience="a", primary_cta="c",
    requested_mix={"blog_post": 1},
)


def test_brief_valid():
    assert validate_brief(CampaignBrief(**BRIEF)) == []


def test_invalid_timezone():
    assert "INVALID_TIMEZONE" in codes(validate_brief(CampaignBrief(**{**BRIEF, "timezone": "Mars/Base"})))


def test_event_outside_month():
    b = CampaignBrief(**{**BRIEF, "event_date": date(2026, 11, 1)})
    assert "EVENT_OUTSIDE_MONTH" in codes(validate_brief(b))


def test_total_items_bounds():
    with pytest.raises(ValueError):
        CampaignBrief(**{**BRIEF, "requested_mix": {"blog_post": 0}})        # total 0
    with pytest.raises(ValueError):
        CampaignBrief(**{**BRIEF, "requested_mix": {"blog_post": 41}})       # total 41


def test_unsupported_content_type_rejected():
    with pytest.raises(ValueError):
        CampaignBrief(**{**BRIEF, "requested_mix": {"newsletter": 2}})