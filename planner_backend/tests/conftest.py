from datetime import date

import pytest

from app.schemas.campaign import Campaign, CampaignItem, Constraints


def make_item(item_id, ctype, d, stage, angle, **kw) -> CampaignItem:
    data = dict(
        id=item_id, content_type=ctype, working_title=f"Title {item_id}",
        planned_date=d, stage=stage, channel="blog" if ctype == "blog_post" else "web",
        audience="Operations leaders at small businesses",
        purpose=f"Purpose of {item_id}", angle=angle, key_points=["point one", "point two"],
        cta="Register for the summit", success_indicator="Registration clicks",
        generation_brief="Use supplied facts only.",
        verified_facts=["Online summit on 15 October 2026"],
    )
    data.update(kw)
    return CampaignItem(**data)


@pytest.fixture
def campaign() -> Campaign:
    items = [
        make_item("i1", "blog_post", date(2026, 10, 2), "pre_event", "Problem framing: why data feels overwhelming"),
        make_item("i2", "blog_post", date(2026, 10, 6), "pre_event", "A practical roadmap starting from one decision"),
        make_item("i3", "press_release", date(2026, 10, 12), "pre_event", "Official summit announcement for the region"),
        make_item("i4", "video_script", date(2026, 10, 13), "pre_event", "Thirty second registration explainer"),
        make_item("i5", "video_script", date(2026, 10, 15), "event_day", "Event-day orientation: what to expect today"),
        make_item("i6", "blog_post", date(2026, 10, 19), "post_event", "Recap plan with outcomes to be confirmed",
                  depends_on_item_ids=["i5"]),
        make_item("i7", "press_release", date(2026, 10, 22), "post_event", "Post-event news angle on small business data"),
        make_item("i8", "blog_post", date(2026, 10, 27), "post_event", "Follow-up lessons and an enquiry invitation",
                  depends_on_item_ids=["i6"]),
    ]
    return Campaign(
        owner_id="user-1", title="AsterCloud Data Summit", month="2026-10",
        timezone="Asia/Kolkata", event_date=date(2026, 10, 15),
        description="An online summit for small-business operations leaders on 15 October 2026.",
        objective="Registrations, then enquiries", audience="Operations leaders",
        primary_cta="Register", verified_facts=["Online", "15 October 2026"],
        requested_mix={"blog_post": 4, "press_release": 2, "video_script": 2},
        constraints=Constraints(no_weekends=True, embargo_date=date(2026, 10, 10)),
        items=items,
    )