import threading
from typing import Protocol

from app.schemas.campaign import Campaign


class RevisionConflict(Exception):
    """The stored revision is not the one the caller loaded."""


class CampaignRepository(Protocol):
    def create(self, campaign: Campaign) -> None: ...
    def get(self, campaign_id: str) -> Campaign | None: ...
    def list_for_owner(self, owner_id: str) -> list[Campaign]: ...
    def replace(self, campaign: Campaign, expected_revision: int) -> None: ...


class InMemoryCampaignRepository:
    """Used by tests and the no-database demo. Data is lost when the server stops."""

    def __init__(self) -> None:
        self._docs: dict[str, dict] = {}
        self._lock = threading.Lock()

    def create(self, campaign: Campaign) -> None:
        with self._lock:
            self._docs[campaign.id] = campaign.model_dump(mode="json")

    def get(self, campaign_id: str) -> Campaign | None:
        doc = self._docs.get(campaign_id)
        return Campaign.model_validate(doc) if doc else None

    def list_for_owner(self, owner_id: str) -> list[Campaign]:
        docs = [d for d in self._docs.values() if d["owner_id"] == owner_id]
        docs.sort(key=lambda d: d["updated_at"], reverse=True)
        return [Campaign.model_validate(d) for d in docs]

    def replace(self, campaign: Campaign, expected_revision: int) -> None:
        with self._lock:
            current = self._docs.get(campaign.id)
            if (current is None or current["revision"] != expected_revision
                    or current["owner_id"] != campaign.owner_id):
                raise RevisionConflict()
            self._docs[campaign.id] = campaign.model_dump(mode="json")


class MongoCampaignRepository:
    """Works with MongoDB Atlas (free cloud) or a local MongoDB."""

    def __init__(self, uri: str, db_name: str) -> None:
        from pymongo import MongoClient
        self._col = MongoClient(uri, serverSelectionTimeoutMS=3000)[db_name]["campaigns"]
        self._col.create_index("owner_id")

    def create(self, campaign: Campaign) -> None:
        doc = campaign.model_dump(mode="json")
        doc["_id"] = doc["id"]
        self._col.insert_one(doc)

    def get(self, campaign_id: str) -> Campaign | None:
        doc = self._col.find_one({"_id": campaign_id})
        if not doc:
            return None
        doc.pop("_id")
        return Campaign.model_validate(doc)

    def list_for_owner(self, owner_id: str) -> list[Campaign]:
        out = []
        for doc in self._col.find({"owner_id": owner_id}).sort("updated_at", -1):
            doc.pop("_id")
            out.append(Campaign.model_validate(doc))
        return out

    def replace(self, campaign: Campaign, expected_revision: int) -> None:
        doc = campaign.model_dump(mode="json")
        doc["_id"] = campaign.id
        res = self._col.replace_one(
            {"_id": campaign.id, "owner_id": campaign.owner_id, "revision": expected_revision}, doc)
        if res.matched_count == 0:
            raise RevisionConflict()