"""Sellorita API gateway entrypoint.

Run locally from the repo root (backing services from docker/docker-compose.dev.yml):
    uvicorn app.main:app --app-dir services/api_gateway --reload

Interactive API docs: http://localhost:8000/api/v1/docs
"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.middleware import BodySizeLimitMiddleware, install_request_logging
from app.routers import campaigns, health, presets, shops
from common.db import get_async_engine
from common.logger import configure_logging, get_logger
from common.settings import get_settings

# Configure logging at import time: uvicorn sets up its own logging before importing
# the app, so doing it here replaces uvicorn's plain-text handlers with our JSON ones.
configure_logging(service_name="api-gateway")
# Our middleware writes the structured access line (route template, duration,
# request_id); uvicorn's own plain-text access line would only duplicate it.
logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
log = get_logger(__name__)

API_PREFIX = "/api/v1"


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    # The API stores and signs media and reads the DB; it never calls the LLM, so its pod
    # is not given the LLM key.
    settings.require(db=True, storage=True)
    log.info("service_started", app_env=settings.app_env, mock_mode=settings.mock_mode)
    yield
    # Close pooled DB connections cleanly so Postgres does not log aborted connections
    # every time a pod is replaced during a RollingUpdate.
    await get_async_engine().dispose()
    log.info("service_stopped")


app = FastAPI(
    title="Sellorita API Gateway",
    version="0.1.0",
    lifespan=lifespan,
    # Everything under /api/v1, so nginx can proxy one prefix to this service.
    docs_url=f"{API_PREFIX}/docs",
    redoc_url=None,
    openapi_url=f"{API_PREFIX}/openapi.json",
)
# BodySizeLimitMiddleware runs inside request_logging so 413 responses get X-Request-ID
# and access logs, while still blocking large bodies before FastAPI buffers/parses them.
app.add_middleware(BodySizeLimitMiddleware)
install_request_logging(app)


def _utf8_safe(value: object) -> object:
    r"""Strings that UTF-8 cannot encode (a lone surrogate, sent as JSON "\ud800") with
    the bad code points escaped, so they can be echoed back in an error."""
    if isinstance(value, str):
        return value.encode("utf-8", "backslashreplace").decode("utf-8")
    if isinstance(value, dict):
        return {k: _utf8_safe(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_utf8_safe(v) for v in value]
    return value


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    # FastAPI's own handler echoes each bad input back. When that input is unencodable
    # text, building the 422 itself crashed and the client got a 500 (finding M2).
    return JSONResponse(
        status_code=422, content={"detail": _utf8_safe(jsonable_encoder(exc.errors()))}
    )


app.include_router(health.router, prefix=API_PREFIX)
app.include_router(shops.router, prefix=API_PREFIX)
app.include_router(presets.router, prefix=API_PREFIX)
app.include_router(campaigns.router, prefix=API_PREFIX)
