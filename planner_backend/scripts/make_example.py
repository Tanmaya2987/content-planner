"""Run from planner_backend:  python scripts/make_example.py"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app.repositories.campaigns import InMemoryCampaignRepository
from app.schemas.campaign import CampaignBrief
from app.services.ai_provider import FixtureProvider
from app.services.export import export_json
from app.services.handoff import MockContentCreationGateway
from app.services.planner import PlannerService
from tests.test_api import BRIEF

svc = PlannerService(InMemoryCampaignRepository(), FixtureProvider(), MockContentCreationGateway())
c = svc.create(CampaignBrief(**BRIEF), "user-1")
c = svc.generate(c.id, "user-1")
out = pathlib.Path(__file__).resolve().parents[2] / "examples" / "astercloud_campaign.json"
out.write_text(json.dumps(export_json(c), indent=2), encoding="utf-8")
print("wrote", out)