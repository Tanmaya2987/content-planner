from typing import Any


class PlannerError(Exception):
    """Every expected failure. The handler in main.py turns it into the spec's error envelope."""

    def __init__(self, code: str, message: str, status_code: int = 400,
                 campaign_revision: int | None = None, details: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.campaign_revision = campaign_revision
        self.details = details


def error_body(code: str, message: str, campaign_revision: int | None = None,
               details: Any = None) -> dict:
    err: dict[str, Any] = {"code": code, "message": message}
    if campaign_revision is not None:
        err["campaignRevision"] = campaign_revision
    if details:
        err["details"] = details
    return {"error": err}