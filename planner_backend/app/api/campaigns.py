from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response

from app.api.deps import get_current_user, get_service
from app.schemas.campaign import CampaignBrief
from app.schemas.responses import (
    CampaignListEntry, CampaignPatch, CampaignView, CreatedResponse, DraftPreview,
    DraftResponse, ErrorResponse, GenerateRequest, ItemPatch,
)
from app.services.export import export_csv, export_json
from app.services.planner import PlannerService, build_view

router = APIRouter(
    tags=["campaign-planner"],
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse},
               404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)


@router.post("/campaigns", status_code=201, response_model=CreatedResponse)
def create_campaign(brief: CampaignBrief, user: str = Depends(get_current_user),
                    svc: PlannerService = Depends(get_service)):
    c = svc.create(brief, user)
    return CreatedResponse(id=c.id, status=c.status, revision=c.revision)


@router.get("/campaigns", response_model=list[CampaignListEntry])
def list_campaigns(user: str = Depends(get_current_user), svc: PlannerService = Depends(get_service)):
    return svc.list_campaigns(user)


@router.get("/campaigns/{campaign_id}", response_model=CampaignView)
def get_campaign(campaign_id: str, user: str = Depends(get_current_user),
                 svc: PlannerService = Depends(get_service)):
    return build_view(svc.get_campaign(campaign_id, user))


@router.patch("/campaigns/{campaign_id}", response_model=CampaignView)
def patch_campaign(campaign_id: str, patch: CampaignPatch, user: str = Depends(get_current_user),
                   svc: PlannerService = Depends(get_service)):
    return build_view(svc.update_brief(campaign_id, user, patch))


@router.post("/campaigns/{campaign_id}/generate", response_model=CampaignView,
             responses={422: {"model": ErrorResponse}, 502: {"model": ErrorResponse},
                        503: {"model": ErrorResponse}})
def generate(campaign_id: str, body: GenerateRequest | None = None,
             user: str = Depends(get_current_user), svc: PlannerService = Depends(get_service)):
    expected = body.expected_revision if body else None
    return build_view(svc.generate(campaign_id, user, expected))


@router.patch("/campaigns/{campaign_id}/items/{item_id}", response_model=CampaignView)
def patch_item(campaign_id: str, item_id: str, patch: ItemPatch,
               user: str = Depends(get_current_user), svc: PlannerService = Depends(get_service)):
    return build_view(svc.edit_item(campaign_id, item_id, user, patch))


@router.get("/campaigns/{campaign_id}/export")
def export(campaign_id: str, format: Literal["json", "csv"] = "json",
           user: str = Depends(get_current_user), svc: PlannerService = Depends(get_service)):
    c = svc.get_campaign(campaign_id, user)
    if format == "csv":
        return Response(content=export_csv(c), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{c.id}.csv"'})
    return JSONResponse(content=export_json(c),
                        headers={"Content-Disposition": f'attachment; filename="{c.id}.json"'})


@router.get("/campaigns/{campaign_id}/items/{item_id}/draft-request", response_model=DraftPreview)
def draft_request(campaign_id: str, item_id: str, user: str = Depends(get_current_user),
                  svc: PlannerService = Depends(get_service)):
    """Preview the exact single-item payload and what still blocks it."""
    return svc.draft_preview(campaign_id, item_id, user)


@router.post("/campaigns/{campaign_id}/items/{item_id}/create-draft", response_model=DraftResponse)
def create_draft(campaign_id: str, item_id: str, user: str = Depends(get_current_user),
                 svc: PlannerService = Depends(get_service)):
    c, workflow_id, request = svc.create_draft(campaign_id, item_id, user)
    return DraftResponse(workflow_id=workflow_id, request=request, campaign=build_view(c))