from collections import Counter

from pydantic import ValidationError

from app.errors import PlannerError
from app.repositories.campaigns import CampaignRepository, RevisionConflict
from app.schemas.campaign import (
    CONTENT_TYPES, Campaign, CampaignBrief, CampaignItem, Strategy, VerificationGap, utcnow,
)
from app.schemas.responses import (
    CampaignListEntry, CampaignPatch, CampaignView, CountRow, DraftPreview,
    IssueOut, ItemPatch, ValidationSummary,
)
from app.services.ai_provider import (
    AIProvider, ProposalRequest, ProviderOutputError, ProviderUnavailable,
)
from app.services.handoff import (
    ContentCreationGateway, assert_handoff_ready, build_workflow_request,
    handoff_blockers, idempotency_key,
)
from app.services.validation import (
    Issue, MixConflict, check_locks, check_mix_against_locks, has_errors,
    validate_brief, validate_plan,
)

# The AI may only fill these. id, status, locked, workflow_id, timestamps are never read from it.
ITEM_FIELDS = (
    "content_type", "working_title", "planned_date", "stage", "channel", "audience", "purpose",
    "angle", "key_points", "cta", "success_indicator", "generation_brief", "verified_facts",
    "verification_needed", "format_details",
)


# ------------------------------------------------------------------ helpers

def issues_to_dicts(issues: list[Issue]) -> list[dict]:
    return [{"code": i.code, "message": i.message, "item_id": i.item_id, "severity": i.severity}
            for i in issues]


def protected_items(items: list[CampaignItem]) -> list[CampaignItem]:
    """Locked items and items that already have a draft are never regenerated."""
    return [i for i in items if i.locked or i.workflow_id]


def as_locked(items: list[CampaignItem]) -> list[CampaignItem]:
    return [i.model_copy(update={"locked": True}) for i in items]


def normalize_mix(mix: dict[str, int]) -> dict[str, int]:
    return {k: v for k, v in mix.items() if v > 0}       # zero means excluded


def build_view(c: Campaign) -> CampaignView:
    issues = validate_plan(c)
    actual = Counter(i.content_type for i in c.items)
    counts = [CountRow(content_type=t, requested=c.requested_mix.get(t, 0), actual=actual.get(t, 0))
              for t in CONTENT_TYPES if t in c.requested_mix or t in actual]
    summary = ValidationSummary(
        valid=bool(c.items) and not has_errors(issues),
        issues=[IssueOut(code=i.code, message=i.message, item_id=i.item_id, severity=i.severity)
                for i in issues],
    )
    return CampaignView(campaign=c, counts=counts, validation=summary)


# ------------------------------------------------------------------ factual safeguards

def _gap(field: str, reason: str, blocking: bool = True) -> VerificationGap:
    return VerificationGap(field=field, reason=reason, blocking=blocking)


def baseline_gaps(item: CampaignItem) -> list[VerificationGap]:
    """Deterministic gaps the AI cannot remove."""
    t, stage = item.content_type, item.stage
    gaps: list[VerificationGap] = []
    if t == "press_release":
        gaps += [
            _gap("key_quote", "No approved spokesperson quote was supplied; a quote must not be invented."),
            _gap("press_contact", "No press contact was supplied."),
            _gap("company_boilerplate", "No company boilerplate was supplied.", False),
        ]
    if t == "case_study":
        gaps += [
            _gap("client_permission", "Client permission to name them has not been confirmed."),
            _gap("verified_results", "No verified results were supplied."),
        ]
    if stage == "post_event":
        gaps.append(_gap("event_outcomes",
                         "Results and outcomes of the event do not exist yet or were not supplied."))
        if t != "press_release":
            gaps += [
                _gap("attendance_figures", "Attendance has not been supplied."),
                _gap("speaker_quotes", "No verified speaker quotes were supplied."),
            ]
    if (t == "video_script" and stage == "pre_event") or t in ("email", "landing_page"):
        gaps.append(_gap("registration_link", "No registration URL was supplied; do not invent one.", False))
    return gaps


def _merge_gaps(model_gaps: list[VerificationGap], base: list[VerificationGap]) -> list[VerificationGap]:
    by_field = {g.field: g for g in model_gaps}
    for g in base:                       # baseline wins: the AI cannot downgrade a blocking gap
        by_field[g.field] = g
    return list(by_field.values())


def _parse_proposal(raw: object, c: Campaign):
    """Turn raw AI output into (Strategy, [(ref, item, depends_on)]). Raises ProviderOutputError."""
    if not isinstance(raw, dict):
        raise ProviderOutputError("proposal is not a JSON object")
    try:
        strategy = Strategy.model_validate(raw.get("strategy"))
    except ValidationError as exc:
        raise ProviderOutputError(f"invalid strategy ({exc.error_count()} problem(s))") from exc
    raw_items = raw.get("items")
    if not isinstance(raw_items, list):
        raise ProviderOutputError("'items' must be a list")

    supplied = set(c.verified_facts)
    parsed = []
    for n, raw_item in enumerate(raw_items):
        if not isinstance(raw_item, dict):
            raise ProviderOutputError(f"item {n} is not an object")
        data = {k: raw_item[k] for k in ITEM_FIELDS if k in raw_item}     # whitelist
        try:
            item = CampaignItem.model_validate(data)
        except ValidationError as exc:
            err = exc.errors()[0]
            raise ProviderOutputError(f"item {n}: {'.'.join(map(str, err['loc']))}: {err['msg']}") from exc
        # provenance: only user-supplied facts may be "verified"
        item.verified_facts = [f for f in item.verified_facts if f in supplied] or list(c.verified_facts)
        item.verification_needed = _merge_gaps(item.verification_needed, baseline_gaps(item))
        deps = raw_item.get("depends_on", [])
        if not isinstance(deps, list):
            raise ProviderOutputError(f"item {n}: depends_on must be a list")
        parsed.append((str(raw_item.get("ref", f"new-{n}")), item, [str(d) for d in deps]))
    return strategy, parsed


# ------------------------------------------------------------------ service

class PlannerService:
    def __init__(self, repo: CampaignRepository, provider: AIProvider,
                 gateway: ContentCreationGateway, max_attempts: int = 3) -> None:
        self.repo = repo
        self.provider = provider
        self.gateway = gateway
        self.max_attempts = max_attempts

    # ---- internals
    def _load(self, campaign_id: str, user_id: str, expected_revision: int | None = None) -> Campaign:
        c = self.repo.get(campaign_id)
        if c is None:
            raise PlannerError("NOT_FOUND", "Campaign not found.", 404)
        if c.owner_id != user_id:
            raise PlannerError("FORBIDDEN", "This campaign belongs to another user.", 403)
        if expected_revision is not None and expected_revision != c.revision:
            raise PlannerError(
                "REVISION_CONFLICT",
                f"The campaign changed (now revision {c.revision}). Reload before editing.",
                409, c.revision)
        return c

    def _save(self, c: Campaign, loaded_revision: int) -> None:
        c.revision = loaded_revision + 1
        c.updated_at = utcnow()
        c.status = "planned" if c.items and not has_errors(validate_plan(c)) else "draft"
        try:
            self.repo.replace(c, loaded_revision)
        except RevisionConflict:
            raise PlannerError("REVISION_CONFLICT",
                               "Someone else changed this campaign at the same time. Reload and retry.",
                               409) from None

    @staticmethod
    def _find_item(c: Campaign, item_id: str) -> CampaignItem:
        item = next((i for i in c.items if i.id == item_id), None)
        if item is None:
            raise PlannerError("ITEM_NOT_FOUND", "Item not found in this campaign.", 404, c.revision)
        return item

    # ---- campaigns
    def create(self, brief: CampaignBrief, user_id: str) -> Campaign:
        issues = validate_brief(brief)
        if has_errors(issues):
            raise PlannerError("INVALID_BRIEF", issues[0].message, 422, details=issues_to_dicts(issues))
        data = brief.model_dump()
        data["requested_mix"] = normalize_mix(data["requested_mix"])
        c = Campaign(owner_id=user_id, **data)          # owner comes from the server, never the body
        self.repo.create(c)
        return c

    def list_campaigns(self, user_id: str) -> list[CampaignListEntry]:
        return [CampaignListEntry(
            id=c.id, title=c.title, month=c.month, event_date=c.event_date, status=c.status,
            revision=c.revision, item_count=len(c.items), requested_total=sum(c.requested_mix.values()),
            updated_at=c.updated_at) for c in self.repo.list_for_owner(user_id)]

    def get_campaign(self, campaign_id: str, user_id: str) -> Campaign:
        return self._load(campaign_id, user_id)

    def update_brief(self, campaign_id: str, user_id: str, patch: CampaignPatch) -> Campaign:
        c = self._load(campaign_id, user_id, patch.expected_revision)
        loaded = c.revision
        changes = {k: v for k, v in patch.model_dump(exclude_unset=True, exclude={"expected_revision"}).items()
                   if v is not None}
        merged = c.model_dump(include=set(CampaignBrief.model_fields))
        merged.update(changes)
        try:
            brief = CampaignBrief(**merged)
        except ValidationError as exc:
            err = exc.errors()[0]
            raise PlannerError("INVALID_BRIEF", f"{'.'.join(map(str, err['loc']))}: {err['msg']}", 422,
                               c.revision) from exc
        issues = validate_brief(brief)
        if has_errors(issues):
            raise PlannerError("INVALID_BRIEF", issues[0].message, 422, c.revision, issues_to_dicts(issues))
        new_mix = normalize_mix(brief.requested_mix)
        try:
            check_mix_against_locks(new_mix, as_locked(protected_items(c.items)))
        except MixConflict as exc:
            raise PlannerError("MIX_CONFLICT", exc.message, 409, c.revision) from exc
        for name in CampaignBrief.model_fields:
            setattr(c, name, getattr(brief, name))
        c.requested_mix = new_mix
        self._save(c, loaded)
        return c

    # ---- generation
    def _assemble(self, c: Campaign, protected: list[CampaignItem], parsed: list) -> list[CampaignItem]:
        pool = [i for i in c.items if not (i.locked or i.workflow_id)]
        ref_map: dict[str, str] = {}
        new_items: list[tuple[CampaignItem, list[str]]] = []
        for ref, item, deps in parsed:
            # reuse the id of a replaced item of the same type+stage so IDs stay stable
            match = next((o for o in pool if o.content_type == item.content_type and o.stage == item.stage), None)
            if match:
                pool.remove(match)
                item.id, item.created_at, item.revision = match.id, match.created_at, match.revision + 1
            ref_map[ref] = item.id
            new_items.append((item, deps))
        for item, deps in new_items:
            item.depends_on_item_ids = [ref_map.get(d, d) for d in deps]
        everything = [p.model_copy(deep=True) for p in protected] + [i for i, _ in new_items]
        return sorted(everything, key=lambda i: (i.planned_date, i.content_type, i.id))

    def generate(self, campaign_id: str, user_id: str, expected_revision: int | None = None) -> Campaign:
        c = self._load(campaign_id, user_id, expected_revision)
        loaded = c.revision

        issues = validate_brief(c)
        if has_errors(issues):
            raise PlannerError("INVALID_BRIEF", issues[0].message, 422, c.revision, issues_to_dicts(issues))

        protected = protected_items(c.items)
        try:
            check_mix_against_locks(c.requested_mix, as_locked(protected))
        except MixConflict as exc:
            raise PlannerError("MIX_CONFLICT", exc.message, 409, c.revision) from exc

        taken = Counter(i.content_type for i in protected)
        open_slots = {t: n - taken.get(t, 0) for t, n in c.requested_mix.items() if n - taken.get(t, 0) > 0}
        if not open_slots and len(protected) == len(c.items):
            return c                                        # everything locked: nothing to do, no AI call

        attempts = self.max_attempts if open_slots else 1
        failure: PlannerError | None = None
        feedback: list[str] = []
        for attempt in range(1, attempts + 1):
            if open_slots:
                req = ProposalRequest(campaign=c, open_slots=open_slots, protected_items=protected,
                                      feedback=feedback, attempt=attempt)
                try:
                    raw = self.provider.propose(req)
                except ProviderUnavailable as exc:
                    raise PlannerError(
                        "AI_UNAVAILABLE",
                        f"The AI service is unavailable ({exc}). Your brief and edits are saved; try again shortly.",
                        503, c.revision) from exc
                try:
                    strategy, parsed = _parse_proposal(raw, c)
                except ProviderOutputError as exc:
                    feedback = [f"Your previous output was malformed: {exc}"]
                    failure = PlannerError(
                        "AI_OUTPUT_INVALID",
                        f"The AI returned malformed output ({exc}) after {attempt} attempt(s). "
                        "Your saved plan is unchanged; please retry.", 502, c.revision)
                    continue
            else:
                strategy, parsed = c.strategy, []

            candidate = self._assemble(c, protected, parsed)
            trial = c.model_copy(update={"items": candidate})
            found = validate_plan(trial) + check_locks([p for p in protected if p.locked], candidate)
            errors = [i for i in found if i.severity == "error"]
            if errors:
                feedback = [i.message for i in errors]
                failure = PlannerError(
                    "PLAN_INVALID",
                    f"The proposed plan breaks {len(errors)} rule(s), for example: {errors[0].message} "
                    "Nothing was saved.", 422, c.revision, issues_to_dicts(errors))
                continue

            c.items = candidate
            c.strategy = strategy
            self._save(c, loaded)                           # atomic: whole plan or nothing
            return c

        assert failure is not None
        raise failure

    # ---- item editing
    def edit_item(self, campaign_id: str, item_id: str, user_id: str, patch: ItemPatch) -> Campaign:
        c = self._load(campaign_id, user_id, patch.expected_revision)
        loaded = c.revision
        item = self._find_item(c, item_id)

        content = {k: v for k, v in patch.model_dump(exclude_unset=True, exclude={"expected_revision"}).items()
                   if v is not None}
        new_status = content.pop("status", None)
        new_locked = content.pop("locked", None)

        if content and item.locked and new_locked is not False:
            raise PlannerError("ITEM_LOCKED", "This item is locked. Unlock it before editing.", 409, c.revision)
        if new_status and item.status == "draft_created":
            raise PlannerError("DRAFT_EXISTS", "A draft already exists for this item; its status cannot change.",
                               409, c.revision)

        data = item.model_dump()
        data.update(content)
        try:
            updated = CampaignItem.model_validate(data)
        except ValidationError as exc:
            err = exc.errors()[0]
            raise PlannerError("INVALID_ITEM", f"{'.'.join(map(str, err['loc']))}: {err['msg']}", 422,
                               c.revision) from exc
        if content:
            updated.revision = item.revision + 1            # lets the UI show "draft may be stale"
            if item.status == "approved":
                updated.status = "proposed"                 # approval applied to the old content
        if new_status:
            updated.status = new_status
        if new_locked is not None:
            updated.locked = new_locked
        updated.updated_at = utcnow()

        c.items = [updated if i.id == item_id else i for i in c.items]
        item_errors = [i for i in validate_plan(c) if i.severity == "error" and i.item_id == item_id]
        if item_errors:
            raise PlannerError("ITEM_INVALID", item_errors[0].message, 422, c.revision,
                               issues_to_dicts(item_errors))
        self._save(c, loaded)
        return c

    # ---- handoff
    def draft_preview(self, campaign_id: str, item_id: str, user_id: str) -> DraftPreview:
        c = self._load(campaign_id, user_id)
        item = self._find_item(c, item_id)
        blockers = [msg for _, msg in handoff_blockers(item)]
        return DraftPreview(ready=not blockers, blockers=blockers, request=build_workflow_request(c, item))

    def create_draft(self, campaign_id: str, item_id: str, user_id: str,
                     expected_revision: int | None = None):
        c = self._load(campaign_id, user_id, expected_revision)
        loaded = c.revision
        item = self._find_item(c, item_id)
        assert_handoff_ready(item, c.revision)
        request = build_workflow_request(c, item)
        try:
            workflow_id = self.gateway.create_workflow(request, idempotency_key(c, item))
        except PlannerError:
            raise
        except Exception as exc:                            # noqa: BLE001
            raise PlannerError("GATEWAY_ERROR", "The content creation gateway failed. Nothing was recorded.",
                               502, c.revision) from exc
        item.status = "draft_created"
        item.workflow_id = workflow_id
        item.draft_revision = item.revision
        item.locked = True                                  # a paid draft is never silently regenerated
        item.updated_at = utcnow()
        self._save(c, loaded)
        return c, workflow_id, request