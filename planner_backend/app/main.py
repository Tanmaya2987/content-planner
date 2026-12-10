from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.campaigns import router
from app.api.deps import get_settings
from app.errors import PlannerError, error_body

app = FastAPI(title="IcyQuill Content Strategy Planner (student)", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in get_settings().cors_origins.split(",") if o.strip()],
    allow_methods=["*"], allow_headers=["*"], expose_headers=["Content-Disposition"],
)

# Mountable anywhere: IcyQuill only needs this one line plus its own identity/storage adapters.
app.include_router(router, prefix="/api/campaign-planner")


@app.exception_handler(PlannerError)
async def planner_error_handler(_: Request, exc: PlannerError):
    return JSONResponse(status_code=exc.status_code,
                        content=error_body(exc.code, exc.message, exc.campaign_revision, exc.details))


@app.exception_handler(RequestValidationError)
async def validation_handler(_: Request, exc: RequestValidationError):
    details = [{"loc": [str(p) for p in e["loc"]], "msg": e["msg"]} for e in exc.errors()]
    first = details[0]
    return JSONResponse(status_code=422, content=error_body(
        "INVALID_INPUT", f"{'.'.join(first['loc'])}: {first['msg']}", details=details))


@app.get("/health")
def health():
    return {"status": "ok"}