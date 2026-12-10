from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Protocol

from app.schemas.campaign import CONTENT_TYPES, Campaign, CampaignItem
from app.services.validation import month_bounds


class ProviderUnavailable(Exception):
    """Timeout, rate limit, network failure."""


class ProviderOutputError(Exception):
    """Output could not be parsed into the expected shape."""


@dataclass
class ProposalRequest:
    campaign: Campaign
    open_slots: dict[str, int]              # how many NEW items per type to propose
    protected_items: list[CampaignItem]     # locked / drafted items; must not be touched
    feedback: list[str] = field(default_factory=list)   # rule violations from the last attempt
    attempt: int = 1


class AIProvider(Protocol):
    name: str

    def propose(self, req: ProposalRequest) -> dict: ...


# ---------------------------------------------------------------- fixture adapter

STAGE_ORDER = ["pre_event", "event_day", "post_event", "evergreen"]

STAGE_CYCLES = {
    "blog_post": ["pre_event", "pre_event", "post_event", "post_event", "evergreen"],
    "press_release": ["pre_event", "post_event"],
    "video_script": ["pre_event", "event_day", "post_event"],
    "social_media": ["pre_event", "event_day", "post_event"],
    "email": ["pre_event", "pre_event", "post_event"],
    "case_study": ["post_event"],
    "thought_leadership": ["pre_event", "post_event"],
    "landing_page": ["pre_event"],
    "geo_content_brief": ["evergreen"],
}
LABELS = {t: t.replace("_", " ") for t in CONTENT_TYPES}
CHANNELS = {
    "blog_post": "blog", "social_media": "linkedin", "email": "email", "case_study": "blog",
    "thought_leadership": "linkedin", "press_release": "newsroom", "video_script": "YouTube",
    "landing_page": "website", "geo_content_brief": "website",
}
PURPOSE = {
    "pre_event": "Build awareness and drive registrations before the event",
    "event_day": "Help attendees get value on the day",
    "post_event": "Follow up and turn interest into enquiries",
    "evergreen": "Provide lasting reference value",
}
SUCCESS = {"pre_event": "Registration clicks", "event_day": "Event-day engagement",
           "post_event": "Enquiries received", "evergreen": "Organic visits"}
JOURNEY = {
    "pre_event": "Learn (pre-event education and announcement)",
    "event_day": "Attend (event-day orientation)",
    "post_event": "Follow up (recap and enquiries)",
    "evergreen": "Revisit (evergreen reference)",
}

# (title, angle, key points) pools; extra items get "(variation N)" so angles stay distinct.
GENERIC_POOLS = {
    "pre_event": [
        ("Why small teams struggle with data",
         "Name the problem operations leaders recognise, without announcing unverified event details.",
         ["Where data pain shows up in daily operations", "Why more tools rarely fix it", "One question to ask first"]),
        ("A practical data roadmap",
         "Offer a small, practical first step and an open question that leads toward registration.",
         ["Identify one decision", "Find the data you already have", "Start small and iterate"]),
        ("What to expect from the summit",
         "Describe the event using only the supplied facts and invite registration.",
         ["Event name, date and format", "Who it is for", "How to register"]),
        ("One decision worth measuring",
         "Start from a single operational decision and the data it needs.",
         ["Pick a decision", "List the evidence it needs", "Decide what to ignore"]),
    ],
    "event_day": [
        ("Today at the summit: how to follow along",
         "Orient attendees using only known facts.", ["What is happening today", "How to take part", "What to note down"]),
        ("Event-day questions worth asking",
         "Help attendees focus on practical questions during the day.", ["Questions for your team", "How to capture ideas", "What to do next"]),
    ],
    "post_event": [
        ("Recap plan",
         "Plan a recap; attendance, speaker quotes and outcomes stay unresolved until verified.",
         ["What the summit set out to cover", "Outcomes (to be supplied)", "Where to go next"]),
        ("Practical lessons and next steps",
         "Turn the topic into follow-up steps and invite enquiries; event-specific claims stay unresolved.",
         ["Three practical next steps", "Common first-week mistakes", "How to get in touch"]),
        ("Questions we hear after an event like this",
         "Answer follow-up questions in general terms and invite enquiries.",
         ["Where to start", "Who should own it", "How to measure progress"]),
    ],
    "evergreen": [
        ("A reusable guide to starting with data",
         "A lasting reference that does not depend on event details.",
         ["Define the decision", "Gather the data", "Review monthly"]),
    ],
}


def _special_pools(c: Campaign) -> dict[tuple[str, str], list[tuple[str, str, list[str]]]]:
    t = c.title
    return {
        ("press_release", "pre_event"): [(
            f"{t}: official announcement",
            "Announce the event after the embargo using only supplied facts.",
            ["Event name, date and online format", "Who it is for", "How to register"])],
        ("press_release", "post_event"): [(
            f"{t}: post-event news",
            "Report the news angle once results, a quote and a contact are verified.",
            ["What happened (only once verified)", "Spokesperson quote (to be supplied)", "Next steps and contact"])],
        ("video_script", "pre_event"): [(
            f"{t}: registration explainer",
            "A short, hook-led explainer on why to register.",
            ["Hook question", "One practical idea", "Registration call to action"])],
        ("video_script", "event_day"): [(
            f"{t}: event-day orientation",
            "Orient viewers on the day using only known facts.",
            ["What is happening today", "How to take part", "Where to find more"])],
        ("video_script", "post_event"): [(
            f"{t}: follow-up message",
            "A short follow-up inviting enquiries without claiming results.",
            ["Thank viewers", "One practical takeaway", "Enquiry call to action"])],
    }


def _valid_day(c: Campaign, d: date) -> bool:
    if c.constraints.no_weekends and d.weekday() >= 5:
        return False
    return d not in c.constraints.blackout_dates


def _valid_days(c: Campaign, lo: date, hi: date) -> list[date]:
    days, d = [], lo
    while d <= hi:
        if _valid_day(c, d):
            days.append(d)
        d += timedelta(days=1)
    return days


def _stage_window(c: Campaign, stage: str) -> tuple[date, date]:
    start, end = month_bounds(c.month)
    if stage == "pre_event":
        return start, c.event_date - timedelta(days=1)
    if stage == "event_day":
        return c.event_date, c.event_date
    if stage == "post_event":
        return c.event_date + timedelta(days=1), end
    return start, end


def _pick(pool: list, start: int, used: set[str]):
    k = start
    while True:
        title, angle, points = pool[k % len(pool)]
        v = k // len(pool)
        if v:
            title, angle = f"{title} (variation {v + 1})", f"{angle} (variation {v + 1})"
        if angle not in used:
            return k, title, angle, list(points)
        k += 1


def _details(c: Campaign, ctype: str, stage: str, title: str, cta: str) -> dict[str, str]:
    if ctype == "press_release":
        d = {"announcement_type": "post-event news" if stage == "post_event" else "event announcement"}
        if c.constraints.embargo_date:
            d["embargo_date"] = c.constraints.embargo_date.isoformat()
        return d
    if ctype == "video_script":
        kind = {"pre_event": "registration explainer", "event_day": "event orientation"}.get(stage, "follow-up")
        return {"video_type": kind, "duration_target": "45 seconds", "hook_style": "open question",
                "scenes": "Hook; one practical idea; call to action",
                "visual_direction": "Simple presenter shots with text overlays"}
    if ctype == "email":
        return {"email_goal": c.objective, "email_subject": f"Subject idea: {title}",
                "email_cta": cta, "segment": c.audience}
    if ctype == "case_study":
        return {"client_permission": "not yet confirmed"}
    if ctype == "geo_content_brief":
        return {"target_question": f"What should {c.audience} know about {c.title}?"}
    return {}


class FixtureProvider:
    """Deterministic stand-in for a model. Same input -> same output, no API key."""

    name = "fixture"
    model = "deterministic-v1"

    def propose(self, req: ProposalRequest) -> dict:
        c = req.campaign
        protected = req.protected_items
        event_ok = _valid_day(c, c.event_date)
        start, end = month_bounds(c.month)

        # 1. which (type, stage) slots need filling
        slots: list[dict] = []
        for ctype in CONTENT_TYPES:
            n = req.open_slots.get(ctype, 0)
            if n == 0:
                continue
            cycle = STAGE_CYCLES[ctype]
            have = [i.stage for i in protected if i.content_type == ctype]
            desired = [cycle[k % len(cycle)] for k in range(n + len(have))]
            for stage in have:
                if stage in desired:
                    desired.remove(stage)
            for stage in desired[:n]:
                if stage == "event_day" and not event_ok:
                    stage = "pre_event"
                slots.append({"content_type": ctype, "stage": stage})

        # 2. choose dates: spread across each stage window, snap to valid days
        load = Counter(i.planned_date for i in protected)
        for stage in STAGE_ORDER:
            group = [s for s in slots if s["stage"] == stage]
            lo, hi = _stage_window(c, stage)
            for j, slot in enumerate(group):
                frac = (j + 0.5) / len(group)
                target = lo + timedelta(days=round((hi - lo).days * frac)) if hi >= lo else lo
                slot_lo = lo
                embargo = c.constraints.embargo_date
                if slot["content_type"] == "press_release" and embargo:
                    slot_lo = max(lo, embargo)
                days = _valid_days(c, slot_lo, hi) if hi >= slot_lo else []
                if not days:   # fallback; the validator will report any real conflict
                    days = [d for d in _valid_days(c, start, end)
                            if not (slot["content_type"] == "press_release" and embargo and d < embargo)]
                planned = (min(days, key=lambda d: (abs((d - target).days) + 3 * load[d], d))
                           if days else target)
                load[planned] += 1
                slot["planned_date"] = planned

        # 3. write the briefs
        specials = _special_pools(c)
        used_angles = {i.angle for i in protected}
        counters: Counter = Counter()
        items: list[dict] = []
        for idx, slot in enumerate(slots):
            ctype, stage = slot["content_type"], slot["stage"]
            if (ctype, stage) in specials:
                key, pool = (ctype, stage), specials[(ctype, stage)]
            else:
                key, pool = ("pool", stage), GENERIC_POOLS[stage]
            k, title, angle, points = _pick(pool, counters[key], used_angles)
            counters[key] = k + 1
            used_angles.add(angle)
            cta = c.primary_cta if stage in ("pre_event", "event_day") else (
                "Send us an enquiry" if stage == "post_event" else "Get in touch")
            facts = "; ".join(c.verified_facts) or "none supplied"
            items.append({
                "ref": f"r{idx}",
                "content_type": ctype, "working_title": title,
                "planned_date": slot["planned_date"].isoformat(), "stage": stage,
                "channel": CHANNELS[ctype], "audience": c.audience,
                "purpose": f"{PURPOSE[stage]} ({title})",
                "angle": angle, "key_points": points, "cta": cta,
                "success_indicator": SUCCESS[stage],
                "generation_brief": (
                    f"Write a {LABELS[ctype]} for {c.audience}. Angle: {angle}. "
                    f"Cover: {'; '.join(points)}. Use only these supplied facts: {facts}. "
                    f"Do not invent quotes, figures, names or results. End with the CTA: {cta}."),
                "verified_facts": list(c.verified_facts),
                "verification_needed": [],
                "format_details": _details(c, ctype, stage, title, cta),
                "depends_on": [],
            })

        # 4. post-event items depend on the event-day item
        event_ref = next((i["ref"] for i in items if i["stage"] == "event_day"), None)
        if event_ref is None:
            event_ref = next((p.id for p in protected if p.stage == "event_day"), None)
        if event_ref:
            for it in items:
                if it["stage"] == "post_event":
                    it["depends_on"] = [event_ref]

        stages = [s for s in STAGE_ORDER
                  if any(i["stage"] == s for i in items) or any(p.stage == s for p in protected)]
        assumptions = ["Only the supplied facts are treated as verified.",
                       "Planned dates are editorial recommendations, not scheduled publications."]
        if c.constraints.embargo_date:
            assumptions.append(f"Announcements wait until the embargo date {c.constraints.embargo_date}.")
        return {
            "strategy": {
                "theme": f"Practical data decisions for {c.audience}",
                "audience_journey": " > ".join(JOURNEY[s] for s in stages),
                "assumptions": assumptions,
            },
            "items": items,
        }


def build_provider(name: str) -> AIProvider:
    if name == "fixture":
        return FixtureProvider()
    raise RuntimeError(f"AI provider '{name}' is added on Day 4. Use AI_PROVIDER=fixture for now.")