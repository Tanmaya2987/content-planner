import csv
import io
import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_service
from app.main import app
from app.repositories.campaigns import InMemoryCampaignRepository
from app.services.ai_provider import FixtureProvider
from app.services.handoff import MockContentCreationGateway
from app.services.planner import PlannerService

BASE = "/api/campaign-planner"
BRIEF = {
    "title": "AsterCloud Data Summit", "month": "2026-10", "timezone": "Asia/Kolkata",
    "event_date": "2026-10-15",
    "description": "An online summit for small-business operations leaders on 15 October 2026.",
    "objective": "Registrations, then enquiries", "audience": "Operations leaders at small businesses",
    "primary_cta": "Register for the summit",
    "verified_facts": ["AsterCloud Data Summit", "Online event", "15 October 2026",
                       "For small-business operations leaders"],
    "requested_mix": {"blog_post": 4, "press_release": 2, "video_script": 2},
    "constraints": {"no_weekends": True, "embargo_date": "2026-10-10"},
}


def h(user="user-1"):
    return {"X-Dev-User": user}


@pytest.fixture
def service():
    return PlannerService(InMemoryCampaignRepository(), FixtureProvider(),
                          MockContentCreationGateway(), max_attempts=3)


@pytest.fixture
def client(service):
    app.dependency_overrides[get_service] = lambda: service
    yield TestClient(app)
    app.dependency_overrides.clear()


def make_plan(client, user="user-1", **over):
    r = client.post(f"{BASE}/campaigns", json={**BRIEF, **over}, headers=h(user))
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    g = client.post(f"{BASE}/campaigns/{cid}/generate", headers=h(user))
    assert g.status_code == 200, g.text
    return cid, g.json()


def items_of(view):
    return view["campaign"]["items"]


def patch_item(client, cid, item_id, body, user="user-1"):
    return client.patch(f"{BASE}/campaigns/{cid}/items/{item_id}", json=body, headers=h(user))


# ---------------------------------------------------------------- generation

def test_fixture_plan_meets_acceptance_criteria(client):
    cid, view = make_plan(client)
    items = items_of(view)
    assert len(items) == 8
    counts = {c["content_type"]: (c["requested"], c["actual"]) for c in view["counts"]}
    assert counts == {"blog_post": (4, 4), "press_release": (2, 2), "video_script": (2, 2)}
    assert view["validation"]["valid"] is True
    assert view["campaign"]["status"] == "planned"
    for i in items:
        d = date.fromisoformat(i["planned_date"])
        assert d.weekday() < 5 and d.year == 2026 and d.month == 10
        if i["content_type"] == "press_release":
            assert d >= date(2026, 10, 10)
    assert len({i["angle"] for i in items}) == 8
    assert view["campaign"]["strategy"]["audience_journey"]


def test_post_event_press_release_flags_missing_facts(client):
    _, view = make_plan(client)
    pr = [i for i in items_of(view) if i["content_type"] == "press_release" and i["stage"] == "post_event"][0]
    fields = {g["field"] for g in pr["verification_needed"]}
    assert {"key_quote", "press_contact", "event_outcomes"} <= fields
    assert set(pr["verified_facts"]) <= set(BRIEF["verified_facts"])


def test_ai_cannot_invent_facts_or_set_system_fields(client, service):
    class Sneaky(FixtureProvider):
        def propose(self, req):
            raw = super().propose(req)
            for it in raw["items"]:
                it["verified_facts"] = it["verified_facts"] + ["Over 5,000 attendees last year"]
                it.update(status="approved", locked=True, workflow_id="wf-hack")
            return raw

    service.provider = Sneaky()
    _, view = make_plan(client)
    for i in items_of(view):
        assert not any("5,000" in f for f in i["verified_facts"])
        assert i["status"] == "proposed" and i["locked"] is False and i["workflow_id"] is None


def test_ai_cannot_break_deterministic_rules(client, service):
    class Weekend(FixtureProvider):
        def propose(self, req):
            raw = super().propose(req)
            raw["items"][0]["planned_date"] = "2026-10-03"   # Saturday
            return raw

    cid = client.post(f"{BASE}/campaigns", json=BRIEF, headers=h()).json()["id"]
    service.provider = Weekend()
    r = client.post(f"{BASE}/campaigns/{cid}/generate", headers=h())
    assert r.status_code == 422 and r.json()["error"]["code"] == "PLAN_INVALID"
    saved = client.get(f"{BASE}/campaigns/{cid}", headers=h()).json()
    assert saved["campaign"]["items"] == [] and saved["campaign"]["revision"] == 1   # nothing half-saved


def test_malformed_ai_output_keeps_previous_plan(client, service):
    cid, before = make_plan(client)

    class Bad:
        name = "bad"
        calls = 0

        def propose(self, req):
            Bad.calls += 1
            return {"strategy": {"theme": "x", "audience_journey": "y"}, "items": [{"nonsense": 1}]}

    service.provider = Bad()
    r = client.post(f"{BASE}/campaigns/{cid}/generate", headers=h())
    assert r.status_code == 502 and r.json()["error"]["code"] == "AI_OUTPUT_INVALID"
    assert Bad.calls == 3                                    # bounded retries
    after = client.get(f"{BASE}/campaigns/{cid}", headers=h()).json()
    assert after["campaign"]["items"] == items_of(before)
    assert after["campaign"]["revision"] == before["campaign"]["revision"]


# ---------------------------------------------------------------- locks and mix

def test_locked_item_identical_after_regeneration(client):
    cid, view = make_plan(client)
    target = items_of(view)[1]
    locked_view = patch_item(client, cid, target["id"], {"locked": True}).json()
    locked_before = next(i for i in items_of(locked_view) if i["id"] == target["id"])

    again = client.post(f"{BASE}/campaigns/{cid}/generate", headers=h()).json()
    locked_after = next(i for i in items_of(again) if i["id"] == target["id"])
    assert json.dumps(locked_before, sort_keys=True) == json.dumps(locked_after, sort_keys=True)
    assert len(items_of(again)) == 8 and again["validation"]["valid"] is True


def test_all_items_locked_regenerates_without_calling_ai(client, service):
    cid, view = make_plan(client)
    for i in items_of(view):
        patch_item(client, cid, i["id"], {"locked": True})

    class Counting:
        name = "counting"
        calls = 0

        def propose(self, req):
            Counting.calls += 1
            return {}

    service.provider = Counting()
    r = client.post(f"{BASE}/campaigns/{cid}/generate", headers=h())
    assert r.status_code == 200 and Counting.calls == 0


def test_mix_conflict_leaves_saved_plan_untouched(client):
    cid, view = make_plan(client)
    for i in items_of(view):
        if i["content_type"] == "press_release":
            patch_item(client, cid, i["id"], {"locked": True})
    before = client.get(f"{BASE}/campaigns/{cid}", headers=h()).json()
    r = client.patch(f"{BASE}/campaigns/{cid}", headers=h(),
                     json={"requested_mix": {"blog_post": 4, "press_release": 1, "video_script": 2}})
    assert r.status_code == 409 and r.json()["error"]["code"] == "MIX_CONFLICT"
    assert "campaignRevision" in r.json()["error"]
    after = client.get(f"{BASE}/campaigns/{cid}", headers=h()).json()
    assert after == before


def test_changed_mix_with_locks_regenerates_remaining(client):
    cid, view = make_plan(client)
    blog = next(i for i in items_of(view) if i["content_type"] == "blog_post")
    patch_item(client, cid, blog["id"], {"locked": True})
    r = client.patch(f"{BASE}/campaigns/{cid}", headers=h(),
                     json={"requested_mix": {"blog_post": 2, "email": 1}})
    assert r.status_code == 200 and r.json()["campaign"]["status"] == "draft"   # plan no longer matches
    g = client.post(f"{BASE}/campaigns/{cid}/generate", headers=h())
    assert g.status_code == 200, g.text
    counts = {c["content_type"]: c["actual"] for c in g.json()["counts"]}
    assert counts == {"blog_post": 2, "email": 1}


# ---------------------------------------------------------------- editing

def test_locked_item_requires_explicit_unlock(client):
    cid, view = make_plan(client)
    iid = items_of(view)[0]["id"]
    patch_item(client, cid, iid, {"locked": True})
    r = patch_item(client, cid, iid, {"working_title": "New title"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "ITEM_LOCKED"
    ok = patch_item(client, cid, iid, {"locked": False, "working_title": "New title"})
    assert ok.status_code == 200


def test_edit_persists_and_weekend_date_rejected(client):
    cid, view = make_plan(client)
    iid = items_of(view)[0]["id"]
    assert patch_item(client, cid, iid, {"working_title": "Edited"}).status_code == 200
    reloaded = client.get(f"{BASE}/campaigns/{cid}", headers=h()).json()
    assert next(i for i in items_of(reloaded) if i["id"] == iid)["working_title"] == "Edited"
    bad = patch_item(client, cid, iid, {"planned_date": "2026-10-03"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "ITEM_INVALID"


def test_revision_conflict(client):
    cid, view = make_plan(client)
    stale = view["campaign"]["revision"] - 1
    r = client.post(f"{BASE}/campaigns/{cid}/generate", json={"expected_revision": stale}, headers=h())
    assert r.status_code == 409 and r.json()["error"]["code"] == "REVISION_CONFLICT"


# ---------------------------------------------------------------- ownership and input

def test_requires_identity(client):
    assert client.get(f"{BASE}/campaigns").status_code == 401


def test_owner_id_in_body_is_ignored(client):
    r = client.post(f"{BASE}/campaigns", json={**BRIEF, "owner_id": "evil"}, headers=h())
    view = client.get(f"{BASE}/campaigns/{r.json()['id']}", headers=h()).json()
    assert view["campaign"]["owner_id"] == "user-1"


def test_second_user_cannot_read_or_edit(client):
    cid, view = make_plan(client)
    iid = items_of(view)[0]["id"]
    assert client.get(f"{BASE}/campaigns/{cid}", headers=h("user-2")).status_code == 403
    assert client.patch(f"{BASE}/campaigns/{cid}", json={"title": "x"}, headers=h("user-2")).status_code == 403
    assert patch_item(client, cid, iid, {"working_title": "x"}, user="user-2").status_code == 403
    assert client.post(f"{BASE}/campaigns/{cid}/generate", headers=h("user-2")).status_code == 403
    assert client.get(f"{BASE}/campaigns", headers=h("user-2")).json() == []
    assert client.get(f"{BASE}/campaigns/nope", headers=h()).status_code == 404


@pytest.mark.parametrize("over", [
    {"timezone": "Mars/Base"},
    {"event_date": "2026-11-01"},
    {"requested_mix": {"newsletter": 2}},
    {"requested_mix": {"blog_post": 41}},
    {"description": ""},
])
def test_invalid_brief_rejected(client, over):
    r = client.post(f"{BASE}/campaigns", json={**BRIEF, **over}, headers=h())
    assert r.status_code == 422 and "error" in r.json()


# ---------------------------------------------------------------- handoff and export

def test_draft_handoff_flow(client):
    cid, view = make_plan(client)
    ready = next(i for i in items_of(view)
                 if i["content_type"] == "blog_post"
                 and not any(g["blocking"] for g in i["verification_needed"]))
    url = f"{BASE}/campaigns/{cid}/items/{ready['id']}/create-draft"

    r = client.post(url, headers=h())                                     # not approved yet
    assert r.status_code == 409 and r.json()["error"]["code"] == "NOT_APPROVED"

    patch_item(client, cid, ready["id"], {"status": "approved"})
    preview = client.get(f"{BASE}/campaigns/{cid}/items/{ready['id']}/draft-request", headers=h()).json()
    assert preview["ready"] is True

    ok = client.post(url, headers=h())
    assert ok.status_code == 200
    body = ok.json()
    assert body["workflow_id"].startswith("mock-workflow-")
    assert body["request"] == preview["request"]
    assert body["request"]["target_platforms"] == ["blog"]
    assert body["request"]["additional_context"]["planner_item_id"] == ready["id"]

    dup = client.post(url, headers=h())
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "DUPLICATE_DRAFT"
    saved = next(i for i in items_of(ok.json()["campaign"]) if i["id"] == ready["id"])
    assert saved["status"] == "draft_created" and saved["workflow_id"] == body["workflow_id"]


def test_unresolved_gaps_block_draft_but_not_approval(client):
    cid, view = make_plan(client)
    pr = next(i for i in items_of(view) if i["content_type"] == "press_release" and i["stage"] == "post_event")
    assert patch_item(client, cid, pr["id"], {"status": "approved"}).status_code == 200
    r = client.post(f"{BASE}/campaigns/{cid}/items/{pr['id']}/create-draft", headers=h())
    assert r.status_code == 409 and r.json()["error"]["code"] == "FACTS_UNRESOLVED"


def test_youtube_channel_is_metadata_not_a_platform(client):
    cid, view = make_plan(client)
    video = next(i for i in items_of(view) if i["content_type"] == "video_script")
    req = client.get(f"{BASE}/campaigns/{cid}/items/{video['id']}/draft-request", headers=h()).json()["request"]
    assert req["target_platforms"] == ["custom"]
    assert req["additional_context"]["display_channel"] == "YouTube"


def test_exports(client):
    cid, _ = make_plan(client)
    js = client.get(f"{BASE}/campaigns/{cid}/export?format=json", headers=h()).json()
    assert js["planned_not_published"] is True and js["label"] == "PLANNED_NOT_PUBLISHED"
    assert "owner_id" not in js["campaign"]
    text = client.get(f"{BASE}/campaigns/{cid}/export?format=csv", headers=h()).text
    rows = list(csv.DictReader(io.StringIO(text)))
    assert len(rows) == 8
    assert {"campaign_id", "item_id", "planned_date", "factual_gap_count", "workflow_id"} <= set(rows[0])
    assert client.get(f"{BASE}/campaigns/{cid}/export?format=xml", headers=h()).status_code == 422