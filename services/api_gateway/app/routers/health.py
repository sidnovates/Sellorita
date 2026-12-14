"""Liveness and readiness probes.

Kubernetes uses them differently:
* **liveness** (`/healthz`): "is the process stuck?" If it fails, K8s *restarts* the pod.
  It must not check dependencies: a Postgres outage would otherwise restart every API
  pod in a loop, which fixes nothing.
* **readiness** (`/readyz`): "can this pod serve traffic right now?" If it fails, K8s
  only *removes the pod from the Service* until it passes again. During a RollingUpdate,
  a new pod gets traffic only once it is ready, which is what makes it zero-downtime.

Readiness depends on PostgreSQL only. Every endpoint needs the database, but only some
need the others: Redis only for queuing a new draft (`POST /campaigns/generate`, which
answers 503 on its own while the queue is down) and MinIO only for uploads (presigned
URLs are signed locally). Failing readiness on them used to pull *every* API pod out
of the Service during a Redis or MinIO blip, taking the whole dashboard down, reviews
and all, with nothing a restart or reroute could fix. They are still checked and
reported, so a dashboard or an alert can see "degraded".
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from common.db import ping_db
from common.logger import get_logger
from common.settings import get_settings
from common.storage import get_storage

router = APIRouter(tags=["health"])
log = get_logger(__name__)

CHECK_TIMEOUT_SECONDS = 3.0


async def check_db() -> bool:
    return await ping_db()


async def check_redis() -> bool:
    client = Redis.from_url(
        get_settings().celery_broker_url, socket_connect_timeout=2, socket_timeout=2
    )
    try:
        return bool(await client.ping())
    finally:
        await client.aclose()


async def check_minio() -> bool:
    return await asyncio.to_thread(get_storage().ping)


# Module-level so tests can replace a single check.
CHECKS: dict[str, Callable[[], Awaitable[bool]]] = {
    "db": check_db,
    "redis": check_redis,
    "minio": check_minio,
}
# Without these the pod cannot serve anything; the rest only degrade some features.
REQUIRED = frozenset({"db"})


async def _run(name: str) -> bool:
    try:
        return await asyncio.wait_for(CHECKS[name](), timeout=CHECK_TIMEOUT_SECONDS)
    except Exception as exc:  # any failure (timeout, refused, auth) means "down"
        log.warning("readiness_check_failed", dependency=name, error=repr(exc))
        return False


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness: the process is up and its event loop is responding."""
    return {"status": "ok"}


@router.get("/readyz", responses={503: {"description": "PostgreSQL is unreachable"}})
async def readyz() -> JSONResponse:
    """Readiness: 503 only when a REQUIRED dependency (PostgreSQL) is down. Redis and
    MinIO are checked too (in parallel) and reported: status "degraded" means the pod
    serves traffic, but drafting or uploads may fail until they are back."""
    names = list(CHECKS)
    results = dict(zip(names, await asyncio.gather(*(_run(n) for n in names)), strict=True))
    body = {name: ("up" if ok else "down") for name, ok in results.items()}
    ready = all(results[name] for name in REQUIRED)
    status = "ok" if all(results.values()) else ("degraded" if ready else "down")
    return JSONResponse({"status": status, **body}, 200 if ready else 503)
